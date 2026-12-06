"""Packaged offline ASR pilot; never downloads or writes user profiles."""
from __future__ import annotations

import atexit
import ctypes
import io
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import wave

from core.abort_watch import AbortedByUser, call_with_cancel


MODELS = {
    "sensevoice-int8": ("轻快 · SenseVoiceSmall", "sensevoice/model.int8.onnx"),
    "firered-ctc-int8": ("中文 · FireRedASR2 CTC", "firered/model.int8.onnx"),
    "qwen3-q4": ("均衡 · Qwen3-ASR 0.6B Q4", "qwen/qwen3-asr-0.6b-q4_k.gguf"),
    "funasr-nano-int8": ("方言 · Fun-ASR-Nano INT8", "funasr/encoder_adaptor.int8.onnx"),
    "qwen3-17b-q4": ("大模型 · Qwen3-ASR 1.7B Q4", "qwen/qwen3-asr-1.7b-q4_k.gguf"),
}
QWEN_MODELS = frozenset({"qwen3-q4", "qwen3-17b-q4"})
_OLD_MAPPING = {
    "medium": "firered-ctc-int8",
    "large-v3-turbo": "qwen3-q4",
    "准确 · Qwen3-ASR Q4": "qwen3-q4",
}
_RUNTIME_LOCK = threading.Lock()
_DLL_HANDLES = []


def preview_root() -> Path | None:
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS) / "asr_preview"
    else:
        supplied = os.environ.get("VOXAI_ASR_PREVIEW_DIR")
        if not supplied:
            return None
        root = Path(supplied)
    return root if (root / "pilot.marker").is_file() else None


def model_key(value: str) -> str:
    for key, (label, _) in MODELS.items():
        if value in (key, label):
            return key
    return _OLD_MAPPING.get(value, "sensevoice-int8")


def model_files(root: Path, key: str) -> tuple[Path, ...]:
    model = root / MODELS[key][1]
    if key in QWEN_MODELS:
        return (model,)
    if key == "funasr-nano-int8":
        tokenizer = model.parent / "Qwen3-0.6B"
        return (model, model.parent / "llm.int8.onnx", model.parent / "embedding.int8.onnx",
                tokenizer / "tokenizer.json", tokenizer / "vocab.json", tokenizer / "merges.txt")
    if key == "firered-ctc-int8":
        return model, model.parent / "tokens.txt", model.parent / "punct.int8.onnx"
    return model, model.parent / "tokens.txt"


def load_sherpa(root: Path):
    with _RUNTIME_LOCK:
        if not _DLL_HANDLES:
            lib = root / "sherpa-runtime/sherpa_onnx/lib"
            search = os.add_dll_directory(str(lib))
            try:
                runtime = ctypes.WinDLL(str(lib / "onnxruntime.dll"))
            except Exception:
                search.close()
                raise
            _DLL_HANDLES.extend((search, runtime))
            sys.path.insert(0, str(root / "sherpa-python"))
        import sherpa_onnx
        return sherpa_onnx


class QwenProcess:
    """Resident authenticated local-only worker. Python never uses system proxies here."""

    def __init__(self, root: Path, threads: int, language: str, gpu: bool = False,
                 device: int = 0, *, key: str = "qwen3-q4"):
        if key not in QWEN_MODELS:
            raise ValueError("未知的 Qwen 模型")
        self._root = root
        self._weight = MODELS[key][1]
        self._threads = threads
        self._gpu = gpu
        self._device = device
        self._language = language or "auto"
        self._proc = None
        self._session = None
        self._url = None
        self._lock = threading.RLock()
        self._closed = False
        atexit.register(self.close)

    def load(self):
        import requests

        with self._lock:
            if self._closed:
                raise RuntimeError("识别器已切换或已取消")
            if self._proc is not None and self._proc.poll() is None:
                return
            self._stop()
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            api_key = secrets.token_urlsafe(32)
            self._url = f"http://127.0.0.1:{port}"
            self._session = requests.Session()
            self._session.trust_env = False
            self._session.headers["Authorization"] = "Bearer " + api_key
            executable = self._root / "crisp" / "crispasr.exe"
            args = [str(executable), "--server", "--host", "127.0.0.1", "--port", str(port),
                    "--api-keys", api_key, "--backend", "qwen3", "-m", self._weight,
                    "-t", str(self._threads), "-l", self._language,
                    "--gpu-backend", "vulkan" if self._gpu else "cpu"]
            args += ["-dev", str(self._device)] if self._gpu else ["--no-gpu"]
            # Remove backend overrides inherited from unrelated tools.
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CRISPASR_")}
            try:
                self._proc = subprocess.Popen(
                    args, cwd=str(self._root), env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                # A failed/busy bind causes this worker to exit. Fail closed on startup errors.
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and self._proc.poll() is None:
                    try:
                        with self._session.get(self._url + "/health", timeout=(.25, .5),
                                               allow_redirects=False) as response:
                            if response.status_code == 200:
                                return
                    except requests.RequestException:
                        pass
                    time.sleep(.12)
                code = self._proc.poll()
                detail = f"进程退出（{code}）" if code is not None else "30 秒内未就绪"
                raise RuntimeError(f"Qwen 本地引擎启动失败：{detail}")
            except Exception:
                self._stop()
                raise

    def _stop(self):
        proc, self._proc = self._proc, None
        session, self._session = self._session, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        if session is not None:
            session.close()

    def close(self):
        with self._lock:
            self._closed = True
            self._stop()
        atexit.unregister(self.close)

    def recognize(self, samples, cancel_check=None):
        self.load()
        pcm = (samples.clip(-1, 1) * 32767).astype("<i2")
        with io.BytesIO() as wire:
            with wave.open(wire, "wb") as output:
                output.setparams((1, 2, 16000, len(pcm), "NONE", "not compressed"))
                output.writeframes(pcm.tobytes())
            payload = wire.getvalue()
        session, url = self._session, self._url

        def request():
            with session.post(url + "/v1/audio/transcriptions",
                              files={"file": ("clip.wav", payload, "audio/wav")},
                              data={"response_format": "json", "language": self._language}, timeout=(2, 90),
                              allow_redirects=False) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Qwen Q4 本地响应失败 ({response.status_code})")
                result = response.json().get("text")
                if not isinstance(result, str):
                    raise RuntimeError("Qwen Q4 返回格式无效")
                return result.strip()

        try:
            return call_with_cancel(request, cancel_check, interval=.06)
        except Exception:
            # Do not accumulate abandoned requests behind a model's serial queue.
            with self._lock:
                self._stop()
            raise


class PreviewEngine:
    def __init__(self, root: Path, key: str, language: str = "", *, threads=4,
                 device: str = "cpu", gpu_id: int = 0):
        self.root, self.key, self.language = root, key, language
        self.threads, self.device, self.gpu_id = threads, device, gpu_id
        self._native = None
        self._punct = None
        self._closed = False
        self._lock = threading.RLock()

    def load(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("识别器已切换")
            if self._native is not None:
                return
            files = model_files(self.root, self.key)
            if any(not file.is_file() for file in files):
                raise RuntimeError("测试模型文件不完整，不能离线加载")
            if self.key in QWEN_MODELS:
                native = QwenProcess(self.root, self.threads, self.language,
                                     self.device == "vulkan", self.gpu_id, key=self.key)
                try:
                    native.load()
                except Exception:
                    native.close()
                    raise
            else:
                sherpa = load_sherpa(self.root)
                opts = dict(num_threads=self.threads, provider="cpu")
                if self.key == "funasr-nano-int8":
                    language = {"zh": "中文", "en": "英文", "ja": "日文"}.get(self.language, "")
                    native = sherpa.OfflineRecognizer.from_funasr_nano(
                        **opts, encoder_adaptor=str(files[0]), llm=str(files[1]),
                        embedding=str(files[2]), tokenizer=str(files[3].parent),
                        language=language, itn=True)
                elif self.key == "sensevoice-int8":
                    lang = self.language if self.language in ("zh", "en", "yue", "ja", "ko") else "auto"
                    native = sherpa.OfflineRecognizer.from_sense_voice(
                        **opts, model=str(files[0]), tokens=str(files[1]), language=lang, use_itn=True)
                else:
                    native = sherpa.OfflineRecognizer.from_fire_red_asr_ctc(
                        **opts, model=str(files[0]), tokens=str(files[1]))
                    self._punct = sherpa.OfflinePunctuation(sherpa.OfflinePunctuationConfig(
                        model=sherpa.OfflinePunctuationModelConfig(ct_transformer=str(files[2]), num_threads=1)))
            self._native = native

    def transcribe(self, samples, cancel_check=None):
        if cancel_check and cancel_check():
            raise AbortedByUser()
        self.load()
        native = self._native
        if self.key in QWEN_MODELS:
            return native.recognize(samples, cancel_check)
        stream = native.create_stream()
        stream.accept_waveform(16000, samples)
        native.decode_stream(stream)
        if cancel_check and cancel_check():
            raise AbortedByUser()
        value = stream.result.text.strip()
        punct = self._punct
        if punct is not None and value:
            revised = punct.add_punctuation(value).strip()
            if lexical_content(value) == lexical_content(revised) and numeric_groups(value) == numeric_groups(revised):
                return revised
        return value

    def close(self):
        # UI may switch while the background thread is in a cold native load.
        self._closed = True
        def teardown():
            with self._lock:
                native, self._native = self._native, None
                self._punct = None
                if isinstance(native, QwenProcess):
                    native.close()
        threading.Thread(target=teardown, daemon=True).start()


def lexical_content(text: str) -> str:
    return "".join(ch for ch in text if not ch.isspace() and not unicodedata.category(ch).startswith("P"))


def numeric_groups(text: str) -> list[str]:
    return re.findall(r"\d+(?:[.,，٫:/：-]\d+)*", text)
