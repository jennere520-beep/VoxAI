"""In-memory PCM turn slicer; ASR/keyword/AEC backends are injected by the host."""
from collections import deque
from dataclasses import dataclass
from io import BytesIO
import wave

from core.steward_voice_session import VoiceTurns


@dataclass(frozen=True)
class TurnAudio:
    token: int
    pcm: bytes
    wake_request: str | None = None

    def wav_bytes(self):
        buffer = BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(self.pcm)
        return buffer.getvalue()


class VoiceTransport:
    """No per-turn recording file, bounded preroll, no pre-consent buffering."""
    def __init__(self, turns=None, preroll_seconds=.36):
        self.turns = turns or VoiceTurns()
        self._preroll = deque()
        self._preroll_bytes = 0
        self._preroll_limit = int(min(max(preroll_seconds, 0), 1) * 32000)
        self._turn = bytearray()
        self._max_bytes = int((self.turns.max_turn + 1.2) * 32000)

    def _reset(self):
        self._preroll.clear()
        self._preroll_bytes = 0
        self._turn.clear()

    def stop(self):
        self._reset()
        return self.turns.stop()

    def _remember(self, chunk):
        self._preroll.append(chunk)
        self._preroll_bytes += len(chunk)
        while self._preroll_bytes > self._preroll_limit and self._preroll:
            self._preroll_bytes -= len(self._preroll.popleft())

    def feed(self, pcm16, now, *, voice=False, near_end=None, locked=False):
        if not isinstance(pcm16, bytes) or not 0 <= len(pcm16) <= 16000 or len(pcm16) % 2:
            raise ValueError("Expected one bounded mono 16 kHz PCM16 frame")
        old_state = self.turns.state
        if not locked:
            if old_state == "listening" or (old_state in {"speaking", "recognizing"} and near_end is True):
                self._remember(pcm16)
            elif old_state == "capturing" and len(self._turn) + len(pcm16) <= self._max_bytes:
                self._turn.extend(pcm16)
            elif old_state in {"speaking", "recognizing"}:
                self._reset()  # Never preserve raw far-end playback as a user turn.
        events = self.turns.observe(now, voice=voice, near_end=near_end, locked=locked)
        clip = None
        for event in events:
            if event.event == "begin_turn_with_preroll":
                self._turn = bytearray(b"".join(self._preroll))
                self._preroll.clear()
                self._preroll_bytes = 0
            elif event.event == "transcribe_turn_keep_mic_open":
                clip = TurnAudio(event.token, bytes(self._turn))
                self._reset()
            elif event.event in {"discard_noise_keep_listening", "stop_mic_and_speech"}:
                self._reset()
        return events, clip
