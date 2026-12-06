"""Small VAD state machine for hands-free application candidate selection.

The controller is deliberately independent from Tk and the recorder.  The UI
polls it with the current RMS level, which keeps audio callbacks free of extra
work and makes the 15-second no-speech contract deterministic and testable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median


WAIT = "wait"
PROCESS = "process"
TIMEOUT = "timeout"


@dataclass
class CandidateVoiceSession:
    """Detect a short spoken choice and decide when it is ready to process."""

    no_speech_timeout: float = 15.0
    hard_timeout: float = 30.0
    calibration_seconds: float = 0.25
    end_silence_seconds: float = 0.9
    minimum_voice_seconds: float = 0.18
    minimum_rms: float = 100.0
    _started_at: float = 0.0
    _voice_started_at: float | None = None
    _last_voice_at: float | None = None
    _baseline: list[float] = field(default_factory=list)
    _voice_hits: int = 0
    _active: bool = False
    _turn_end_silence: float | None = None

    def begin(self, now: float, *, freeform: bool = False) -> None:
        self._started_at = float(now)
        self._voice_started_at = None
        self._last_voice_at = None
        self._baseline.clear()
        self._voice_hits = 0
        self._active = True
        self._turn_end_silence = max(1.35, self.end_silence_seconds) if freeform else None

    def cancel(self) -> None:
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    @property
    def heard_voice(self) -> bool:
        return self._voice_started_at is not None

    def _threshold(self) -> float:
        if not self._baseline:
            return self.minimum_rms
        # The lower half is less likely to contain the beginning of a word.
        ordered = sorted(self._baseline)
        lower_half = ordered[:max(1, (len(ordered) + 1) // 2)]
        floor = median(lower_half)
        return max(self.minimum_rms, floor * 2.5)

    def observe(self, now: float, rms: float, paused: bool = False) -> str:
        if not self._active:
            return WAIT
        current = float(now)
        elapsed = max(0.0, current - self._started_at)
        level = max(0.0, float(rms))

        if paused:
            if elapsed >= self.hard_timeout:
                self._active = False
                return TIMEOUT
            return WAIT

        if elapsed <= self.calibration_seconds:
            self._baseline.append(level)
        else:
            threshold = self._threshold()
            is_voice = level >= threshold
            if self._voice_started_at is None:
                self._voice_hits = self._voice_hits + 1 if is_voice else 0
                if self._voice_hits >= 2:
                    self._voice_started_at = current
                    self._last_voice_at = current
            elif is_voice:
                self._last_voice_at = current
            else:
                # Slowly adapt only downward so speech never raises the floor.
                if level < threshold / 2.5:
                    self._baseline.append(level)
                    if len(self._baseline) > 20:
                        del self._baseline[:-20]

        if self._voice_started_at is None:
            if elapsed >= self.no_speech_timeout:
                self._active = False
                return TIMEOUT
            return WAIT

        voice_span = current - self._voice_started_at
        silence_span = current - (self._last_voice_at or current)
        if (voice_span >= self.minimum_voice_seconds and
                silence_span >= (self._turn_end_silence or self.end_silence_seconds)):
            self._active = False
            return PROCESS
        if elapsed >= self.hard_timeout:
            self._active = False
            return PROCESS
        return WAIT
