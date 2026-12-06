"""Crash-resilient segmented transcription for meetings and other long modes."""
from __future__ import annotations

import json
import queue
import re
import struct
import threading
import time
import uuid
import wave
from datetime import datetime
from pathlib import Path


DEFAULT_LONG_MODE_KEYWORDS = (
    "会议", "访谈", "采访", "讲座", "课堂记录", "听课记录",
    "庭审记录", "会诊记录", "会议纪要", "长录音",
)


def is_long_recording_scene(scene: str, display_name: str = "", config=None) -> bool:
    """Return whether a scene should use the disk-backed long-recording lane."""
    if config is not None and not bool(config.get("long_recording_enabled", True)):
        return False
    configured = (config.get("long_recording_modes", []) if config is not None else []) or []
    keywords = tuple(str(item).strip() for item in configured if str(item).strip())
    if not keywords:
        keywords = DEFAULT_LONG_MODE_KEYWORDS
    names = (str(scene or ""), str(display_name or ""))
    return any(keyword in name for keyword in keywords for name in names)


_TOKEN_RE = re.compile(r"[\u3400-\u9fff]|[A-Za-z0-9_+#.\-]+")


def _tokens_with_positions(text: str):
    return [(match.group(0).casefold(), match.start(), match.end())
            for match in _TOKEN_RE.finditer(text or "")]


def merge_transcript_pair(left: str, right: str, max_tokens: int = 100) -> str:
    """Merge two overlap-recorded transcripts without ever deleting unique text."""
    left = str(left or "").strip()
    right = str(right or "").strip()
    if not left:
        return right
    if not right:
        return left
    left_tokens = _tokens_with_positions(left)
    right_tokens = _tokens_with_positions(right)
    maximum = min(max_tokens, len(left_tokens), len(right_tokens))
    # Require two matching tokens. A single common Chinese character is too
    # weak and could remove valid content.
    for size in range(maximum, 1, -1):
        if ([token[0] for token in left_tokens[-size:]]
                == [token[0] for token in right_tokens[:size]]):
            cutoff = right_tokens[size - 1][2]
            remainder = right[cutoff:].lstrip(" ，,。.!！?？;；:：、\n\t")
            if not remainder:
                return left
            separator = "" if left[-1:] in "，,。.!！?？;；:：、\n" else ""
            return left + separator + remainder
    return left + "\n" + right


def merge_transcripts(parts) -> str:
    merged = ""
    for part in parts:
        merged = merge_transcript_pair(merged, str(part or ""))
    return merged.strip()


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as stream:
            return stream.getnframes() / max(1, stream.getframerate())
    except Exception:
        return 0.0


def split_wav_overlap(path: Path, output_dir: Path,
                      overlap_seconds: float = 0.8) -> tuple:
    """Split a WAV in half with overlap; every input frame appears in output."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "rb") as source:
        params = source.getparams()
        frame_count = source.getnframes()
        raw = source.readframes(frame_count)
    frame_width = max(1, params.nchannels * params.sampwidth)
    midpoint = frame_count // 2
    overlap = max(0, int(params.framerate * float(overlap_seconds)))
    left_end = min(frame_count, midpoint + overlap)
    right_start = max(0, midpoint - overlap)
    outputs = []
    for suffix, start, end in (("a", 0, left_end), ("b", right_start, frame_count)):
        target = output_dir / f"{Path(path).stem}_{suffix}.wav"
        with wave.open(str(target), "wb") as stream:
            stream.setparams(params)
            stream.writeframes(raw[start * frame_width:end * frame_width])
        outputs.append(target)
    return tuple(outputs)


def repair_interrupted_part_wav(path: Path) -> Path:
    """Repair the standard PCM WAV sizes left stale by a hard process exit."""
    path = Path(path)
    raw = bytearray(path.read_bytes())
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError(f"无法恢复未完成音频: {path.name}")
    data_pos = raw.find(b"data", 12)
    if data_pos < 0 or data_pos + 8 > len(raw):
        raise ValueError(f"未找到 WAV 数据段: {path.name}")
    data_start = data_pos + 8
    raw[4:8] = struct.pack("<I", len(raw) - 8)
    raw[data_pos + 4:data_pos + 8] = struct.pack("<I", len(raw) - data_start)
    repaired = path.with_name(path.name.replace(".part.wav", ".wav"))
    temp = repaired.with_suffix(".repairing.wav")
    temp.write_bytes(raw)
    temp.replace(repaired)
    path.unlink(missing_ok=True)
    return repaired


def create_session_directory(root: Path, scene: str) -> Path:
    safe_scene = re.sub(r"[^\w\u3400-\u9fff-]+", "_", str(scene or "通用"))[:24]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    directory = Path(root) / f"{stamp}_{safe_scene}_{uuid.uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    return directory


class LongRecordingSession:
    """Persist segments, transcribe sequentially, retry and expose live text."""

    def __init__(self, directory: Path, scene: str, action: str,
                 recognize_callback, progress_callback=None,
                 status_callback=None, cancel_check=None,
                 existing: bool = False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.scene = str(scene or "通用")
        self.action = str(action or "normal")
        self.recognize_callback = recognize_callback
        self.progress_callback = progress_callback
        self.status_callback = status_callback or (lambda _message: None)
        self.cancel_check = cancel_check or (lambda: False)
        self.manifest_path = self.directory / "manifest.json"
        self._lock = threading.RLock()
        self._queue = queue.Queue()
        self._closed = False
        self._segments = []
        if existing and self.manifest_path.is_file():
            self._load_existing()
        else:
            self._manifest = {
                "schema": 1,
                "scene": self.scene,
                "action": self.action,
                "status": "recording",
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "segments": [],
            }
            self._write_manifest()
        self._thread = threading.Thread(
            target=self._worker, name="VoxAI-LongTranscription", daemon=True)
        self._thread.start()
        if existing:
            self._queue_existing_pending()

    def _load_existing(self) -> None:
        self._manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        self.scene = str(self._manifest.get("scene") or self.scene)
        self.action = str(self._manifest.get("action") or self.action)
        self._segments = list(self._manifest.get("segments") or [])

    def _write_manifest(self) -> None:
        with self._lock:
            self._manifest["updated_at"] = datetime.now().isoformat(timespec="seconds")
            self._manifest["segments"] = self._segments
            temp = self.manifest_path.with_suffix(".json.tmp")
            temp.write_text(
                json.dumps(self._manifest, ensure_ascii=False, indent=2),
                encoding="utf-8")
            temp.replace(self.manifest_path)

    def accept_segment(self, path: Path, index: int, duration: float) -> None:
        record = {
            "index": int(index), "file": Path(path).name,
            "duration": round(float(duration), 3), "status": "pending",
            "text_file": f"segment_{int(index):04d}.txt",
            "attempts": 0,
        }
        with self._lock:
            self._segments.append(record)
            self._segments.sort(key=lambda item: int(item.get("index", 0)))
            self._write_manifest()
        self._queue.put(record)

    def _queue_existing_pending(self) -> None:
        for part in sorted(self.directory.glob("segment_*.part.wav")):
            try:
                repair_interrupted_part_wav(part)
            except Exception as exc:
                self.status_callback(f"{part.name} 恢复失败，原文件仍保留: {exc}")
        known = {str(item.get("file")) for item in self._segments}
        next_index = max(
            (int(item.get("index", 0)) for item in self._segments), default=0) + 1
        for path in sorted(self.directory.glob("segment_*.wav")):
            if path.name not in known:
                self._segments.append({
                    "index": next_index, "file": path.name,
                    "duration": round(wav_duration(path), 3),
                    "status": "pending",
                    "text_file": f"segment_{next_index:04d}.txt",
                    "attempts": 0,
                })
                next_index += 1
        self._segments.sort(key=lambda item: int(item.get("index", 0)))
        self._manifest["status"] = "recovering"
        self._write_manifest()
        for record in self._segments:
            path = self.directory / str(record.get("file") or "")
            text_path = self.directory / str(record.get("text_file") or "")
            if record.get("status") == "done" and text_path.is_file():
                continue
            if path.is_file():
                record["status"] = "pending"
                self._queue.put(record)

    def finish_capture(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._manifest["status"] = "transcribing"
            self._manifest["capture_finished_at"] = datetime.now().isoformat(
                timespec="seconds")
            self._write_manifest()
        self._queue.put(None)

    def wait(self, timeout=None) -> bool:
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()

    def _call_recognizer(self, path: Path) -> str:
        result = self.recognize_callback(path)
        return str(getattr(result, "text", result) or "").strip()

    def _recognize_with_fallback(self, path: Path, depth: int = 0) -> str:
        for attempt in range(2):
            if self.cancel_check():
                return ""
            text = self._call_recognizer(path)
            if text:
                return text
            if attempt == 0:
                self.status_callback(f"{path.stem} 识别未完成，正在重试")
                time.sleep(0.2)
        if depth >= 2 or wav_duration(path) < 45.0 or self.cancel_check():
            return ""
        self.status_callback(f"{path.stem} 仍未识别，自动细分后重试")
        children = split_wav_overlap(
            path, self.directory / "retry_segments", overlap_seconds=0.8)
        texts = [self._recognize_with_fallback(child, depth + 1)
                 for child in children]
        return merge_transcripts(texts) if all(texts) else ""

    def _worker(self) -> None:
        while True:
            record = self._queue.get()
            if record is None:
                break
            path = self.directory / str(record.get("file") or "")
            index = int(record.get("index", 0))
            try:
                record["status"] = "recognizing"
                record["attempts"] = int(record.get("attempts", 0)) + 1
                self._write_manifest()
                text = self._recognize_with_fallback(path)
                if text:
                    text_path = self.directory / str(record["text_file"])
                    text_path.write_text(text, encoding="utf-8")
                    record["status"] = "done"
                    record["error"] = ""
                else:
                    record["status"] = "failed"
                    record["error"] = "未获得有效转写，音频已保留"
            except Exception as exc:
                record["status"] = "failed"
                record["error"] = str(exc)[:300]
            self._write_manifest()
            self._notify_progress(index)
        with self._lock:
            if self._manifest.get("status") not in {"complete", "cancelled"}:
                self._manifest["status"] = "transcribed"
                self._write_manifest()

    def _notify_progress(self, index: int) -> None:
        callback = self.progress_callback
        if not callable(callback):
            return
        callback(self.transcript(), index, self.done_count, self.failed_indices)

    @property
    def done_count(self) -> int:
        with self._lock:
            return sum(item.get("status") == "done" for item in self._segments)

    @property
    def failed_indices(self) -> tuple:
        with self._lock:
            return tuple(int(item.get("index", 0)) for item in self._segments
                         if item.get("status") == "failed")

    def transcript(self) -> str:
        texts = []
        with self._lock:
            records = tuple(self._segments)
        for record in records:
            if record.get("status") != "done":
                continue
            path = self.directory / str(record.get("text_file") or "")
            if path.is_file():
                texts.append(path.read_text(encoding="utf-8"))
        return merge_transcripts(texts)

    def complete(self, final_text: str, keep_audio: bool = True) -> None:
        (self.directory / "full_transcript.txt").write_text(
            self.transcript(), encoding="utf-8")
        (self.directory / "final_text.txt").write_text(
            str(final_text or ""), encoding="utf-8")
        with self._lock:
            self._manifest["status"] = "complete"
            self._manifest["completed_at"] = datetime.now().isoformat(
                timespec="seconds")
            self._manifest["audio_retained"] = bool(keep_audio)
            self._write_manifest()
        if not keep_audio and not self.failed_indices:
            for pattern in ("segment_*.wav", "segment_*.part.wav"):
                for path in self.directory.glob(pattern):
                    path.unlink(missing_ok=True)
            retry_dir = self.directory / "retry_segments"
            if retry_dir.is_dir():
                for path in retry_dir.glob("*.wav"):
                    path.unlink(missing_ok=True)

    def fail_finalization(self, reason: str) -> None:
        with self._lock:
            self._manifest["status"] = "finalize_failed"
            self._manifest["finalize_error"] = str(reason or "")[:500]
            self._write_manifest()


def recoverable_session_directories(root: Path) -> tuple:
    result = []
    for manifest in sorted(Path(root).glob("*/manifest.json")):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except Exception:
            continue
        if payload.get("status") not in {"complete", "cancelled"}:
            if any(manifest.parent.glob("segment_*.wav")):
                result.append(manifest.parent)
    return tuple(result)
