"""Performance facade for companion scheduling."""

from datetime import datetime
import time

from core.companion_service_impl import *  # noqa: F401,F403
from core.companion_service_impl import CompanionService as _CompanionService
from core.companion_service_impl import RoutineScheduler as _RoutineScheduler


class CompanionService(_CompanionService):
    """Use ephemeral automatic location only to select a conversational scene."""

    def __init__(self, config):
        super().__init__(config)
        self._runtime_location = ""
        self._location_presence = "unknown"

    def set_runtime_location(self, label: str, presence: str = "unknown") -> None:
        self._runtime_location = str(label or "").strip()[:40]
        normalized = str(presence or "unknown").strip().lower()
        self._location_presence = (
            normalized if normalized in {"work", "home", "away", "unknown"}
            else "unknown")

    def location_presence(self) -> str:
        return self._location_presence

    def location_for(self, kind: str) -> str:
        # Compatibility method: reminder text must never prepend a location.
        # ``location_presence`` still selects home/work language in render().
        return ""


class RoutineScheduler(_RoutineScheduler):
    def __init__(self, config, db_path, activity_monitor=None):
        super().__init__(config, db_path)
        self.activity_monitor = activity_monitor
        self.attach_companion(CompanionService(config))
        self._activity_state = {
            "continuous_since": None,
            "last_reminder": None,
            "awaiting_rest": False,
            "rest_completed": False,
        }
        self._activity_acknowledged_at = None
        # Keep the last observed physical input across scheduler polls.  The
        # activity sampler can see the first input after a long pause before
        # this scheduler ever sees an idle snapshot.
        self._last_input_at = None

    def _reset_activity_cycle(self) -> None:
        self._activity_state.update(
            continuous_since=None, last_reminder=None,
            awaiting_rest=False, rest_completed=False)
        self._activity_acknowledged_at = None

    def proactive_allowed(self) -> bool:
        """Only greet when an unlocked user is actually using the computer."""
        if self.activity_monitor is None:
            return True
        snapshot = self.activity_monitor.snapshot()
        return bool(
            getattr(snapshot, "available", False)
            and not getattr(snapshot, "session_locked", False)
            and getattr(snapshot, "engaged", False))

    def acknowledge_work_break(self, event_id: str = "", now=None) -> None:
        """Wait for new physical input after a reminder is acknowledged."""
        if str(event_id or "").startswith("work-rest-"):
            self._activity_acknowledged_at = (
                time.time() if now is None else float(now))

    @staticmethod
    def _inside_window(minute: int, start: int, end: int) -> bool:
        if start < end:
            return start <= minute < end
        if start > end:
            return minute >= start or minute < end
        return False

    def _work_schedule_allows(self, current: datetime) -> bool:
        enabled = {
            item["id"]: item for item in normalized_routines(
                self.config.get("companion_routines", [])) if item["enabled"]}
        clocks = {}
        for key, item in enabled.items():
            hour, minute = map(int, item["time"].split(":"))
            clocks[key] = hour * 60 + minute
        minute = current.hour * 60 + current.minute
        start, end = clocks.get("work_start"), clocks.get("off_work")
        if start is not None and end is not None:
            active = self._inside_window(minute, start, end)
        elif start is not None:
            active = minute >= start
        elif end is not None:
            active = minute < end
        else:
            active = True
        if not active:
            return False
        pause_start = clocks.get("lunch", clocks.get("nap_start"))
        pause_end = clocks.get("nap_end")
        if (pause_start is not None and pause_end is not None
                and self._inside_window(minute, pause_start, pause_end)):
            return False
        return True

    def _work_break_due(self, now: float) -> list:
        # Disabled means fully idle: no periodic state write and no WAL churn.
        if not self.config.get("work_break_enabled", False):
            self._reset_activity_cycle()
            return []
        if not self._work_schedule_allows(datetime.fromtimestamp(now)):
            # Off-hours and configured lunch/nap are real schedule boundaries.
            # A manual focus/countdown timer remains available at any time.
            self._reset_activity_cycle()
            return []
        if self.activity_monitor is None:
            # Preserve the deterministic wall-clock behavior used by V3 callers
            # and compatibility tests. Runtime V4 always supplies a monitor.
            return super()._work_break_due(now)

        snapshot = self.activity_monitor.snapshot()
        if not getattr(snapshot, "available", False):
            # Lost samples (including sleep/resume) break continuity.  Do not
            # let elapsed wall time turn an old active sample into a reminder.
            self._reset_activity_cycle()
            self._last_input_at = None
            return []
        if getattr(snapshot, "session_locked", False):
            # Locking the workstation is a real break boundary.  Never carry
            # the pre-lock continuous-use interval into the unlocked session.
            self._reset_activity_cycle()
            self._last_input_at = None
            return []
        work_minutes = max(5, min(240, int(self.config.get("work_minutes", 45))))
        rest_minutes = max(1, min(60, int(self.config.get("rest_minutes", 10))))
        repeat_minutes = max(5, min(120, int(
            self.config.get("work_break_repeat_minutes", 15))))
        state = self._activity_state

        # A fresh input sample can hide the preceding idle age (it becomes
        # nearly zero immediately).  Compare actual last-input timestamps so
        # an unsampled long break cannot inherit the old work interval.
        input_at = (float(snapshot.observed_at)
                    - max(0.0, float(snapshot.input_idle_seconds)))
        previous_input_at = self._last_input_at
        if previous_input_at is None or input_at < previous_input_at:
            self._last_input_at = input_at
        elif input_at > previous_input_at + 0.5:
            self._last_input_at = input_at
            if (input_at - previous_input_at >= rest_minutes * 60
                    and not snapshot.video_playing):
                state["continuous_since"] = None
                state["last_reminder"] = None
                self._activity_acknowledged_at = None
                if not state["rest_completed"]:
                    state["awaiting_rest"] = False

        rested = (not snapshot.video_playing and
                  snapshot.input_idle_seconds >= rest_minutes * 60)
        if rested:
            if state["awaiting_rest"]:
                state["rest_completed"] = True
            state["continuous_since"] = None
            state["last_reminder"] = None
            self._activity_acknowledged_at = None
            return []

        acknowledged = self._activity_acknowledged_at
        if acknowledged is not None:
            # Convert the current input-idle age to wall time.  The margin
            # excludes the click/Enter that acknowledged this very reminder.
            last_input_at = now - max(0.0, float(snapshot.input_idle_seconds))
            if last_input_at <= float(acknowledged) + 1.0:
                return []
            # Real use resumed. Start a complete new work interval rather than
            # immediately continuing the old fifteen-minute repeat cycle.
            state.update(
                continuous_since=now, last_reminder=None,
                awaiting_rest=False, rest_completed=False)
            self._activity_acknowledged_at = None
            return []

        if not snapshot.engaged:
            # Short inactivity is not a real break and must not reset continuity.
            return []

        if state["continuous_since"] is None:
            state["continuous_since"] = now
            if state["rest_completed"]:
                state["rest_completed"] = False
                state["awaiting_rest"] = False
                message = self.companion.render("work", "工作")
                return [ReminderEvent(
                    f"work-resume-{int(now)}", "work", "工作", message)]
            return []

        if now - float(state["continuous_since"]) < work_minutes * 60:
            return []
        last = state["last_reminder"]
        if last is not None and now - float(last) < repeat_minutes * 60:
            return []
        state["last_reminder"] = now
        state["awaiting_rest"] = True
        message = self.companion.render("rest", "休息")
        return [ReminderEvent(
            f"work-rest-{int(now)}", "rest", "休息", message)]
