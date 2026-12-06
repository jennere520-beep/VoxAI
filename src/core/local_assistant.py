"""Performance facade with intelligent local application routing."""
from __future__ import annotations

import re
import time

from core.companion_service import CompanionService
from core.local_assistant_feature_impl import *  # noqa: F401,F403
from core.local_assistant_feature_impl import LocalCommandRouter as _FeatureRouter
from core.local_assistant_impl import LocalCommandResult


class LocalCommandRouter(_FeatureRouter):
    ROUTINE_POLL_SECONDS = 20.0

    def _route_mode(self, text: str) -> LocalCommandResult:
        result = super()._route_mode(text)
        if result.handled and result.action == "companion_mode":
            return LocalCommandResult(
                True, CompanionService.mode_introduction(result.payload),
                result.action, payload=result.payload)
        return result

    def _route_app(self, text: str) -> LocalCommandResult:
        launcher = self.app_launcher
        if launcher is None:
            return LocalCommandResult(False)

        pending = bool(getattr(launcher, "_pending", ()))
        can_confirm = getattr(launcher, "can_handle_confirmation", None)
        if pending and (
                (callable(can_confirm) and can_confirm(text)) or
                "确认打开" in text or
                re.search(r"第[一二三123]个", text)):
            decision = launcher.confirm(text)
            return LocalCommandResult(
                True, decision.message, "app_" + decision.status,
                payload=decision)

        explicit_launch = bool(re.search(r"(?:打开|启动|运行|唤起).+", text))
        capability = getattr(launcher, "recognizes_capability_request", None)
        capability_launch = bool(
            callable(capability) and capability(text))
        if not explicit_launch and not capability_launch:
            return LocalCommandResult(False)

        # Feature switches and timers keep their existing routes.
        if any(feature in text for feature in
               ("专注", "倒计时", "模式", "提醒", "热点提示")):
            return LocalCommandResult(False)
        decision = launcher.decide(text)
        return LocalCommandResult(
            True, decision.message, "app_" + decision.status,
            payload=decision)

    def collect_due(self, now=None) -> tuple:
        # Explicit datetimes are deterministic tests/manual checks and must not
        # be throttled. Runtime idle polling uses monotonic time.
        if now is None:
            current = time.monotonic()
            previous = float(getattr(self, "_last_routine_poll", 0.0) or 0.0)
            if current - previous < self.ROUTINE_POLL_SECONDS:
                return ()
            self._last_routine_poll = current
        return super().collect_due(now)
