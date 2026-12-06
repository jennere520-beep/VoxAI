"""Bounded Windows speech queue used only for timer/focus completion."""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import queue
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.request import getproxies, proxy_bypass
from urllib.parse import urlsplit

from core.tts_runtime import load_edge_tts

edge_tts = load_edge_tts()


SPEECH_STYLE_OPTIONS = (
    ("natural", "晓晓 · 自然神经女声（联网）"),
    ("gentle", "晓伊 · 温柔神经女声（联网）"),
    ("bright", "晓晓 · 活力神经女声（联网）"),
    ("calm", "云希 · 沉稳神经男声（联网）"),
    ("offline", "慧慧 · 本地离线女声"),
)
_SPEECH_STYLE_KEYS = frozenset(key for key, _label in SPEECH_STYLE_OPTIONS)
_NEURAL_STYLES = {
    "natural": ("zh-CN-XiaoxiaoNeural", "+0%", "+0Hz"),
    "gentle": ("zh-CN-XiaoyiNeural", "-8%", "+0Hz"),
    "bright": ("zh-CN-XiaoxiaoNeural", "+8%", "+8Hz"),
    "calm": ("zh-CN-YunxiNeural", "-6%", "-6Hz"),
}
_PREVIEW_TEXT = "你好呀，我会在倒计时或专注结束时这样提醒你。"


_POWERSHELL_SCRIPT = (
    "[Console]::InputEncoding=[System.Text.Encoding]::UTF8;"
    "$text=[Console]::In.ReadToEnd();"
    "if([string]::IsNullOrWhiteSpace($text)){exit 0};"
    "$style=$env:VOXAI_TTS_STYLE;"
    "try{"
    "Add-Type -AssemblyName System.Runtime.WindowsRuntime;"
    "$null=[Windows.Media.SpeechSynthesis.SpeechSynthesizer,"
    "Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime];"
    "$synth=New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer;"
    "$rate=1.0;$pitch=1.0;$voiceName='Microsoft Huihui';"
    "switch($style){"
    "'gentle'{$rate=0.90;$pitch=0.98;$voiceName='Microsoft Yaoyao'};"
    "'bright'{$rate=1.08;$pitch=1.05;$voiceName='Microsoft Yaoyao'};"
    "'calm'{$rate=0.88;$pitch=0.94;$voiceName='Microsoft Kangkang'};"
    "default{$rate=1.0;$pitch=1.0;$voiceName='Microsoft Huihui'}};"
    "$voices=[Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices;"
    "$voice=$voices|Where-Object {$_.DisplayName -eq $voiceName}|Select-Object -First 1;"
    "if($null -eq $voice){$voice=$voices|Where-Object {$_.Language -eq 'zh-CN'}|"
    "Select-Object -First 1};"
    "if($null -eq $voice){throw 'No Windows speech voice available'};"
    "$synth.Voice=$voice;$synth.Options.SpeakingRate=$rate;"
    "$synth.Options.AudioPitch=$pitch;"
    "$operation=$synth.SynthesizeTextToStreamAsync($text);"
    "$method=[System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object {"
    "$_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and "
    "$_.GetParameters().Count -eq 1 -and "
    "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'}|"
    "Select-Object -First 1;"
    "$task=$method.MakeGenericMethod("
    "[Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke($null,@($operation));"
    "$task.Wait();$speechStream=$task.Result;"
    "$netStream=[System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($speechStream);"
    "$player=New-Object System.Media.SoundPlayer;$player.Stream=$netStream;"
    "$player.Load();$player.PlaySync();"
    "$player.Dispose();$netStream.Dispose();$speechStream.Dispose();$synth.Dispose();"
    "exit 0}catch{};"
    "$rate=0;$pitch=0;"
    "switch($style){"
    "'gentle'{$rate=-1;$pitch=3};"
    "'bright'{$rate=2;$pitch=2};"
    "'calm'{$rate=-2;$pitch=-3};"
    "default{$rate=0;$pitch=0}};"
    "$speaker=New-Object -ComObject SAPI.SpVoice;"
    "$zhVoice=$speaker.GetVoices()|Where-Object {"
    "try{$_.GetAttribute('Language') -match '(^|;)804(;|$)'}catch{$false}}|"
    "Select-Object -First 1;"
    "if($zhVoice){$speaker.Voice=$zhVoice};"
    "$speaker.Rate=$rate;"
    "$escaped=[System.Security.SecurityElement]::Escape($text);"
    "$pitchText=if($pitch -gt 0){'+'+$pitch}else{[string]$pitch};"
    "$ssml='<pitch middle=\"'+$pitchText+'\">'+$escaped+'</pitch>';"
    "[void]$speaker.Speak($ssml,8)"
)


@dataclass(frozen=True)
class _SpeechRequest:
    text: str
    style: Optional[str] = None
    preview: bool = False
    completed: Optional[Callable[[], None]] = None
    generation: int = 0
    expires: float = 0.0


class SpeechNotifier:
    """Serialize TTS without blocking Tk or speaking into active recordings."""

    def __init__(self, enabled: Callable[[], bool],
                 busy_check: Optional[Callable[[], bool]] = None,
                 runner: Optional[Callable[[str], None]] = None,
                 style: Optional[Callable[[], str]] = None):
        self.enabled = enabled
        self.busy_check = busy_check or (lambda: False)
        self.runner = runner
        self.style = style or (lambda: "natural")
        self._queue: queue.Queue[Optional[_SpeechRequest]] = queue.Queue(maxsize=4)
        self._stop = threading.Event()
        self._generation = 0
        self._thread = threading.Thread(
            target=self._run, name="VoxAI-TimerSpeech", daemon=True)
        self._thread.start()

    @staticmethod
    def command() -> tuple[str, ...]:
        return (
            "powershell.exe", "-Sta", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command", _POWERSHELL_SCRIPT,
        )

    _neural_retry_after = 0.0
    _neural_route_failures = {}
    _neural_last_route = {}

    @classmethod
    def _neural_routes(cls):
        """Windows HTTP proxies must be explicitly applied to WSS as well.

        aiohttp's environment lookup is scheme-specific: an https proxy does
        not become a wss proxy automatically. An explicit empty proxy is a
        per-request direct route; no global proxy/environment flags are changed.
        """
        try:
            proxies = getproxies()
            if isinstance(edge_tts, type(os)):
                from importlib import import_module
                constants = import_module(edge_tts.__name__ + ".constants")
                if proxy_bypass(urlsplit(constants.WSS_URL).hostname or ""):
                    proxies = {}
        except OSError:
            proxies = {}
        proxy = next((proxies.get(key, "") for key in ("wss", "https", "http")
                      if isinstance(proxies.get(key), str) and proxies.get(key)), "")
        try:
            if proxy and (urlsplit(proxy).scheme not in {"http", "https"} or not urlsplit(proxy).hostname):
                proxy = ""  # No unverified SOCKS adapter or TLS bypass.
        except ValueError:
            proxy = ""
        fingerprint = tuple(sorted((str(k), str(v)) for k, v in proxies.items()))
        choices = [("proxy", proxy), ("direct", "")] if proxy else [("direct", "")]
        preferred = cls._neural_last_route.get(fingerprint)
        if preferred:
            choices.sort(key=lambda item: item[0] != preferred)
        return fingerprint, tuple(choices)

    @classmethod
    async def _save_neural(cls, text, voice, rate, pitch, path, proxy, cancel_check):
        task = asyncio.create_task(edge_tts.Communicate(
            text, voice=voice, rate=rate, pitch=pitch, proxy=proxy,
            connect_timeout=3, receive_timeout=8).save(str(path)))
        deadline = time.monotonic() + 12
        try:
            while not task.done():
                if cancel_check is not None and cancel_check():
                    raise asyncio.CancelledError()
                if time.monotonic() >= deadline:
                    raise TimeoutError("TTS synthesis timed out")
                await asyncio.wait({task}, timeout=.05)
            await task
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    @staticmethod
    def _play_mp3_windows(path: Path, cancel_check=None) -> bool:
        """Play a generated MP3 synchronously on the worker thread."""
        if os.name != "nt":
            return False
        alias = "voxai_tts_" + uuid.uuid4().hex
        send = ctypes.windll.winmm.mciSendStringW
        opened = False
        try:
            opened = send(
                f'open "{path}" type mpegvideo alias {alias}',
                None, 0, None) == 0
            if not opened:
                return False
            if cancel_check is None:
                return send(f"play {alias} wait", None, 0, None) == 0
            if send(f"play {alias}", None, 0, None) != 0:
                return False
            mode = ctypes.create_unicode_buffer(64)
            while True:
                if cancel_check():
                    send(f"stop {alias}", None, 0, None)
                    return False
                mode.value = ""
                if send(f"status {alias} mode", mode, len(mode), None) != 0:
                    return False
                if mode.value.casefold() in {"stopped", "not ready", ""}:
                    return True
                time.sleep(0.05)
        finally:
            if opened:
                send(f"close {alias}", None, 0, None)

    @classmethod
    def _speak_neural(cls, text: str, style: str, cancel_check=None) -> bool:
        """Use a natural online neural voice; fail closed to local speech."""
        profile = _NEURAL_STYLES.get(style)
        if edge_tts is None or profile is None:
            return False
        if cancel_check is not None and cancel_check():
            return False
        voice, rate, pitch = profile
        fd, filename = tempfile.mkstemp(prefix="voxai_tts_", suffix=".mp3")
        os.close(fd)
        path = Path(filename)
        try:
            fingerprint, routes = cls._neural_routes()
            generated = False
            for route, proxy in routes:
                if cancel_check is not None and cancel_check():
                    return False
                key = (fingerprint, route)
                if cls._neural_route_failures.get(key, 0) > time.monotonic():
                    continue
                started = time.monotonic()
                try:
                    asyncio.run(cls._save_neural(text, voice, rate, pitch, path, proxy, cancel_check))
                    if not path.is_file() or path.stat().st_size < 1024:
                        raise RuntimeError("TTS returned no usable audio")
                    cls._neural_last_route[fingerprint] = route
                    cls._neural_route_failures.pop(key, None)
                    generated = True
                    logging.getLogger("voice_input").info("TTS synthesis route=%s seconds=%.2f", route, time.monotonic() - started)
                    break
                except asyncio.CancelledError:
                    return False
                except Exception as exc:
                    # A VPN toggle changes the fingerprint immediately. For an
                    # unchanged route, retry shortly instead of blacklisting all
                    # neural voices for five minutes after any single failure.
                    cls._neural_route_failures[key] = time.monotonic() + 5
                    logging.getLogger("voice_input").warning("TTS route=%s failed=%s", route, type(exc).__name__)
                    path.unlink(missing_ok=True)
            if not generated:
                return False
            if cancel_check is not None and cancel_check():
                return False
            if not path.is_file() or path.stat().st_size < 1024:
                raise RuntimeError("neural speech returned no usable audio")
            if not cls._play_mp3_windows(path, cancel_check):
                if cancel_check is not None and cancel_check():
                    return False
                raise RuntimeError("Windows could not play neural speech audio")
            cls._neural_retry_after = 0.0
            return True
        except Exception:
            # Playback errors must not blacklist a working network route.
            cls._neural_retry_after = 0.0
            return False
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    @classmethod
    def _speak_local_windows(cls, text: str, style: str = "natural",
                             cancel_check=None) -> None:
        if os.name != "nt":
            return
        selected_style = style if style in _SPEECH_STYLE_KEYS else "natural"
        if selected_style == "offline":
            selected_style = "natural"
        environment = os.environ.copy()
        environment["VOXAI_TTS_STYLE"] = selected_style
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs = dict(
            text=True, encoding="utf-8", stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, shell=False, creationflags=creationflags,
            env=environment)
        if cancel_check is None:
            subprocess.run(
                cls.command(), input=text, timeout=45, check=False, **kwargs)
            return
        process = subprocess.Popen(
            cls.command(), stdin=subprocess.PIPE, **kwargs)
        try:
            if process.stdin is not None:
                process.stdin.write(text)
                process.stdin.close()
            deadline = time.monotonic() + 45.0
            while process.poll() is None:
                if cancel_check() or time.monotonic() >= deadline:
                    process.terminate()
                    try:
                        process.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    return
                time.sleep(0.05)
        finally:
            if process.poll() is None:
                process.terminate()

    @classmethod
    def _speak_windows(cls, text: str, style: str = "natural",
        cancel_check=None) -> None:
        selected_style = cls.normalize_style(style)
        if selected_style != "offline":
            neural = (cls._speak_neural(text, selected_style)
                      if cancel_check is None else
                      cls._speak_neural(text, selected_style, cancel_check))
            if neural:
                return
        if cancel_check is not None and cancel_check():
            return
        if cancel_check is None:
            cls._speak_local_windows(text, selected_style)
        else:
            cls._speak_local_windows(text, selected_style, cancel_check)

    @staticmethod
    def style_options() -> tuple[tuple[str, str], ...]:
        return SPEECH_STYLE_OPTIONS

    @staticmethod
    def normalize_style(value: str) -> str:
        clean = str(value or "").strip().casefold()
        return clean if clean in _SPEECH_STYLE_KEYS else "natural"

    def _enqueue(self, request: _SpeechRequest) -> bool:
        if self._stop.is_set():
            return False
        try:
            self._queue.put_nowait(request)
            return True
        except queue.Full:
            # A stale timer announcement is less useful than the newest one.
            discarded = None
            try:
                discarded = self._queue.get_nowait()
            except queue.Empty:
                pass
            if discarded is not None and discarded.completed is not None:
                try:
                    discarded.completed()
                except Exception:
                    pass
            try:
                self._queue.put_nowait(request)
                return True
            except queue.Full:
                return False

    def announce(self, text: str,
                 completed: Optional[Callable[[], None]] = None, *, offline=False) -> bool:
        clean = str(text or "")[:300]
        if not clean.strip() or self._stop.is_set() or not bool(self.enabled()):
            return False
        return self._enqueue(_SpeechRequest(
            clean, style="offline" if offline else None, completed=completed, generation=self._generation,
            expires=(time.monotonic() + 5.0 if completed else 0.0)))

    def preview(self, style: str) -> bool:
        """Preview is explicit user intent, so it works even if announcements are off."""
        return self._enqueue(_SpeechRequest(
            _PREVIEW_TEXT, style=self.normalize_style(style), preview=True,
            generation=self._generation))

    def cancel(self) -> None:
        """Stop current speech and discard queued announcements immediately."""
        self._generation += 1
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                request = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if request is None:
                break
            deadline = request.expires or time.monotonic() + 30.0
            while not self._stop.is_set() and self.busy_check() and time.monotonic() < deadline:
                self._stop.wait(0.25)
            if self._stop.is_set():
                break
            cancelled = lambda: (
                self._stop.is_set() or request.generation != self._generation)
            if cancelled():
                continue
            try:
                expired = lambda: bool(request.expires and time.monotonic() >= request.expires)
                if expired() or self.busy_check():
                    pass
                elif self.runner is not None:
                    self.runner(request.text)
                else:
                    selected_style = request.style or self.normalize_style(self.style())
                    self._speak_windows(request.text, selected_style, lambda: cancelled() or expired())
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
            finally:
                if request.completed is not None and not cancelled():
                    try:
                        request.completed()
                    except Exception:
                        pass

    def stop(self) -> None:
        self.cancel()
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)

