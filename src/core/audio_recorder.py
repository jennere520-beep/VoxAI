"""Audio recording based on sounddevice."""
from __future__ import annotations

import queue
import threading
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import numpy as np
import sounddevice as sd


@dataclass(frozen=True)
class CaptureDeviceDecision:
    device: Optional[int]
    name: str
    avoided_system_audio: bool = False
    blocked: bool = False


class SegmentedWaveWriter:
    """Write continuous PCM into overlap-safe WAV segments off the audio thread."""

    def __init__(self, directory: Path, sample_rate: int = 16000,
                 channels: int = 1, sample_width: int = 2,
                 target_seconds: float = 180.0,
                 max_seconds: float = 300.0,
                 overlap_seconds: float = 0.8,
                 silence_rms: float = 140.0,
                 segment_callback=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.sample_width = int(sample_width)
        self.target_samples = max(
            self.sample_rate, int(float(target_seconds) * self.sample_rate))
        self.max_samples = max(
            self.target_samples, int(float(max_seconds) * self.sample_rate))
        self.overlap_bytes = max(
            0, int(float(overlap_seconds) * self.sample_rate)
            * self.channels * self.sample_width)
        self.silence_rms = max(0.0, float(silence_rms))
        self.segment_callback = segment_callback
        self.files = []
        self.error = None
        # Never block PortAudio. At 16-kHz mono, disk normally drains this
        # unbounded queue hundreds of times faster than it fills.
        self._queue = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name="VoxAI-SegmentedWaveWriter", daemon=True)
        self._thread.start()

    def write(self, pcm_bytes: bytes, rms: float) -> None:
        if not self._closed and pcm_bytes:
            self._queue.put((bytes(pcm_bytes), float(rms)))

    def close(self, timeout: float = 15.0) -> tuple:
        if not self._closed:
            self._closed = True
            self._queue.put(None)
        self._thread.join(timeout=max(0.1, float(timeout)))
        if self._thread.is_alive():
            raise RuntimeError("长录音分段写盘超时，已完成的音频仍保留")
        if self.error is not None:
            raise RuntimeError(f"长录音分段写盘失败: {self.error}")
        return tuple(self.files)

    def _open_segment(self, index: int, prefix: bytes):
        part_path = self.directory / f"segment_{index:04d}.part.wav"
        final_path = self.directory / f"segment_{index:04d}.wav"
        stream = wave.open(str(part_path), "wb")
        stream.setnchannels(self.channels)
        stream.setsampwidth(self.sample_width)
        stream.setframerate(self.sample_rate)
        if prefix:
            stream.writeframesraw(prefix)
        return stream, part_path, final_path

    def _run(self) -> None:
        stream = None
        part_path = None
        final_path = None
        prefix = b""
        tail = bytearray()
        segment_index = 1
        new_samples = 0
        total_bytes = 0

        def finish_segment() -> None:
            nonlocal stream, part_path, final_path, new_samples, total_bytes
            if stream is None:
                return
            stream.close()
            stream = None
            part_path.replace(final_path)
            duration = total_bytes / max(
                1, self.sample_rate * self.channels * self.sample_width)
            self.files.append(final_path)
            callback = self.segment_callback
            if callable(callback):
                callback(final_path, segment_index, duration)
            part_path = final_path = None
            new_samples = 0
            total_bytes = 0

        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                raw, rms = item
                if stream is None:
                    stream, part_path, final_path = self._open_segment(
                        segment_index, prefix)
                    total_bytes = len(prefix)
                    prefix = b""
                stream.writeframesraw(raw)
                total_bytes += len(raw)
                new_samples += len(raw) // max(
                    1, self.channels * self.sample_width)
                if self.overlap_bytes:
                    tail.extend(raw)
                    if len(tail) > self.overlap_bytes:
                        del tail[:-self.overlap_bytes]

                if (new_samples >= self.max_samples
                        or (new_samples >= self.target_samples
                            and rms <= self.silence_rms)):
                    finish_segment()
                    # The next segment repeats this tail: duplicates are safer
                    # than a missing word at a boundary and are removed in text.
                    prefix = bytes(tail)
                    segment_index += 1
            finish_segment()
        except Exception as exc:
            self.error = exc
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass


class AudioRecorder:
    """Record microphone audio while optionally rejecting playback capture devices."""

    SAMPLE_RATE = 16000
    CHANNELS = 1
    DTYPE = np.int16
    SYSTEM_AUDIO_MARKERS = (
        "stereo mix", "\u7acb\u4f53\u58f0\u6df7\u97f3", "what u hear", "wave out",
        "loopback", "monitor of", "\u7535\u8111\u626c\u58f0\u5668", "speaker output",
        "audio output", "output with sst",
    )
    MICROPHONE_MARKERS = (
        "microphone", "\u9ea6\u514b\u98ce", "mic ", "headset", "\u8033\u673a", "input",
    )

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None):
        self.status_callback = status_callback or (lambda msg: None)
        self._frames: List[np.ndarray] = []
        self._recording = False
        self._paused = False
        self._stream: Optional[sd.InputStream] = None
        self._lock = threading.Lock()
        self._last_rms = 0.0
        self._sample_count = 0
        self._sum_squares = 0.0
        self._active_device_name = ""
        self._system_audio_guard_active = False
        self._segment_writer = None
        self._segment_files = ()

    @staticmethod
    def list_devices() -> List[Tuple[int, str]]:
        """Return all PortAudio input devices as (index, name)."""
        devices = []
        for index, device in enumerate(sd.query_devices()):
            if device.get("max_input_channels", 0) > 0:
                devices.append((index, str(device["name"])))
        return devices

    @staticmethod
    def default_device_index() -> int:
        try:
            return int(sd.default.device[0])
        except Exception:
            return 0

    @classmethod
    def is_system_audio_device_name(cls, name: str) -> bool:
        normalized = str(name or "").casefold()
        return any(marker.casefold() in normalized
                   for marker in cls.SYSTEM_AUDIO_MARKERS)

    @classmethod
    def _supports_recognition_format(cls, device: int) -> bool:
        try:
            sd.check_input_settings(
                device=device, channels=cls.CHANNELS,
                dtype=cls.DTYPE, samplerate=cls.SAMPLE_RATE)
            return True
        except Exception:
            return False

    @classmethod
    def decide_capture_device(cls, device: Optional[int],
                              ignore_system_audio: bool) -> CaptureDeviceDecision:
        """Choose a real microphone when playback-loopback filtering is enabled."""
        try:
            devices = list(sd.query_devices())
        except Exception:
            devices = []
        default_index = cls.default_device_index()
        requested_index = default_index if device is None else int(device)
        requested = (devices[requested_index]
                     if 0 <= requested_index < len(devices) else {})
        requested_name = str(requested.get("name", "\u9ed8\u8ba4\u9ea6\u514b\u98ce"))

        if not ignore_system_audio:
            return CaptureDeviceDecision(device, requested_name)
        if (requested and requested.get("max_input_channels", 0) > 0
                and not cls.is_system_audio_device_name(requested_name)):
            return CaptureDeviceDecision(device, requested_name)

        candidates = []
        for index, entry in enumerate(devices):
            name = str(entry.get("name", ""))
            if entry.get("max_input_channels", 0) <= 0:
                continue
            if cls.is_system_audio_device_name(name):
                continue
            if not cls._supports_recognition_format(index):
                continue
            normalized = name.casefold()
            score = 0
            if index == default_index:
                score += 100
            if any(marker.casefold() in normalized
                   for marker in cls.MICROPHONE_MARKERS):
                score += 30
            # MME devices commonly accept the required 16 kHz directly.
            if int(entry.get("hostapi", -1)) == 0:
                score += 10
            candidates.append((score, -index, index, name))
        if not candidates:
            return CaptureDeviceDecision(
                None, requested_name, avoided_system_audio=True, blocked=True)
        _, _, selected_index, selected_name = max(candidates)
        return CaptureDeviceDecision(
            selected_index, selected_name,
            avoided_system_audio=(selected_index != requested_index))

    def start(self, device: Optional[int] = None,
              ignore_system_audio: bool = False,
              segment_dir: Optional[Path] = None,
              segment_callback=None,
              segment_seconds: float = 180.0,
              segment_max_seconds: float = 300.0,
              segment_overlap_seconds: float = 0.8,
              segment_silence_rms: float = 140.0, command_aec=None) -> bool:
        """Start recording, rejecting loopback/stereo-mix sources when requested."""
        decision = (CaptureDeviceDecision(None, "Windows 默认麦克风") if command_aec and device is None and not ignore_system_audio
                    else self.decide_capture_device(device, ignore_system_audio))
        if decision.blocked:
            self.status_callback(
                "\u5df2\u5f00\u542f\u5ffd\u7565\u672c\u673a\u64ad\u653e\u58f0\u97f3\uff0c\u4f46\u6ca1\u6709\u627e\u5230\u53ef\u7528\u7684\u771f\u5b9e\u9ea6\u514b\u98ce")
            return False
        if decision.avoided_system_audio:
            self.status_callback(
                f"\u5df2\u907f\u5f00\u672c\u673a\u64ad\u653e\u6355\u83b7\u8bbe\u5907\uff0c\u6539\u7528\u9ea6\u514b\u98ce\uff1a{decision.name}")

        with self._lock:
            if self._recording:
                return False
            self._frames.clear()
            self._sample_count = 0
            self._sum_squares = 0.0
            self._recording = True
            self._paused = False
            self._last_rms = 0.0
            self._active_device_name = decision.name
            self._system_audio_guard_active = bool(ignore_system_audio)
            self._segment_files = ()

        if segment_dir is not None:
            try:
                self._segment_writer = SegmentedWaveWriter(
                    segment_dir, sample_rate=self.SAMPLE_RATE,
                    channels=self.CHANNELS, sample_width=2,
                    target_seconds=segment_seconds,
                    max_seconds=segment_max_seconds,
                    overlap_seconds=segment_overlap_seconds,
                    silence_rms=segment_silence_rms,
                    segment_callback=segment_callback)
            except Exception as exc:
                with self._lock:
                    self._recording = False
                self.status_callback(f"启动长录音分段失败: {exc}")
                return False

        try:
            if command_aec and device is None and decision.device is None:
                from core.voice_capture import CommandCapture
                def notify(ready):
                    with self._lock:
                        if not self._recording or self._stream is not stream:
                            return
                        if not ready:
                            self._frames.clear()
                            self._sample_count = self._sum_squares = self._last_rms = 0
                    command_aec(stream, ready)
                stream = CommandCapture(
                    lambda pcm: self._audio_callback(np.frombuffer(pcm, dtype="<i2").reshape(-1, 1), len(pcm)//2, None, None, stream),
                    notify)
                self._stream = stream
                stream.start()
                return True
            self._stream = sd.InputStream(
                samplerate=self.SAMPLE_RATE,
                channels=self.CHANNELS,
                dtype=self.DTYPE,
                device=decision.device,
                callback=self._audio_callback,
                blocksize=1024,
            )
            self._stream.start()
            suffix = "\uff08\u5df2\u5ffd\u7565\u672c\u673a\u64ad\u653e\u6355\u83b7\u901a\u9053\uff09" if ignore_system_audio else ""
            self.status_callback(f"\u5f55\u97f3\u5f00\u59cb\uff0c\u8bf7\u8bf4\u8bdd...{suffix}")
            return True
        except Exception as exc:
            with self._lock:
                self._recording = False
                self._system_audio_guard_active = False
            writer, self._segment_writer = self._segment_writer, None
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
            self.status_callback(f"\u542f\u52a8\u5f55\u97f3\u5931\u8d25: {exc}")
            return False

    def stop(self) -> None:
        with self._lock:
            self._recording = False
            self._paused = False
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        writer, self._segment_writer = self._segment_writer, None
        if writer is not None:
            try:
                self._segment_files = writer.close()
            except Exception as exc:
                self.status_callback(str(exc))
        self.status_callback("\u5f55\u97f3\u5df2\u505c\u6b62")

    def pause(self) -> None:
        with self._lock:
            if not self._recording or self._paused:
                return
            self._paused = True
        self.status_callback("\u5f55\u97f3\u5df2\u6682\u505c")

    def resume(self) -> None:
        with self._lock:
            if not self._recording or not self._paused:
                return
            self._paused = False
        self.status_callback("\u5f55\u97f3\u7ee7\u7eed\u4e2d...")

    def _audio_callback(self, indata, frames, time_info, status, owner=None) -> None:
        # Do not add type annotations: sounddevice supplies a CData time_info
        # object and compiled Cython annotation checks would reject it.
        with self._lock:
            if not self._recording or self._paused or owner is not None and owner is not self._stream:
                return
            samples = indata.astype(np.float32, copy=False)
            squares = float(np.dot(samples.ravel(), samples.ravel()))
            self._sample_count += samples.size
            self._sum_squares += squares
            self._last_rms = float(np.sqrt(squares / max(1, samples.size)))
            writer = self._segment_writer
            if writer is None:
                self._frames.append(indata.copy())
            else:
                writer.write(indata.tobytes(), self._last_rms)

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def recorded_rms(self) -> float:
        with self._lock:
            if not self._sample_count:
                return 0.0
            return float(np.sqrt(self._sum_squares / self._sample_count))

    @property
    def rms(self) -> float:
        with self._lock:
            return self._last_rms

    @property
    def active_device_name(self) -> str:
        with self._lock:
            return self._active_device_name

    @property
    def command_pending(self):
        ready = getattr(self._stream, "ready", None)
        return ready is not None and not ready.is_set()

    @property
    def system_audio_guard_active(self) -> bool:
        with self._lock:
            return self._system_audio_guard_active

    @property
    def is_segmented(self) -> bool:
        with self._lock:
            return self._segment_writer is not None or bool(self._segment_files)

    @property
    def segment_files(self) -> tuple:
        with self._lock:
            return tuple(self._segment_files)

    def discard(self) -> None:
        with self._lock:
            self._frames.clear()
            self._last_rms = 0.0
            self._sample_count = 0
            self._sum_squares = 0.0

    def get_audio_data(self) -> Optional[np.ndarray]:
        with self._lock:
            if not self._frames:
                return None
            return np.concatenate(self._frames, axis=0)

    def save(self, filepath: Path) -> Optional[Path]:
        with self._lock:
            frames = tuple(self._frames)
            sample_count = self._sample_count
        if not frames or sample_count == 0:
            self.status_callback("\u6ca1\u6709\u5f55\u5230\u97f3\u9891\u6570\u636e")
            return None
        try:
            filepath = Path(filepath)
            filepath.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(filepath), "wb") as stream:
                stream.setnchannels(self.CHANNELS)
                stream.setsampwidth(2)
                stream.setframerate(self.SAMPLE_RATE)
                for start in range(0, len(frames), 256):
                    batch = b"".join(
                        frame.tobytes() for frame in frames[start:start + 256])
                    stream.writeframesraw(batch)
            duration = sample_count / self.SAMPLE_RATE
            self.status_callback(
                f"\u5f55\u97f3\u5df2\u4fdd\u5b58: {filepath.name} ({duration:.1f}s)")
            return filepath
        except Exception as exc:
            self.status_callback(f"\u4fdd\u5b58\u5f55\u97f3\u5931\u8d25: {exc}")
            return None

    def duration(self) -> float:
        with self._lock:
            return self._sample_count / self.SAMPLE_RATE
