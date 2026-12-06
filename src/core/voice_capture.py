"""Shared integrity-checked Windows AEC source for wake, chat and F7."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading

from utils.paths import get_project_root


HEADER = b"VOXVOICE1 16000 PCM16 AEC\n"


def voice_assets():
    return (Path(sys._MEIPASS) / "steward_voice" if getattr(sys, "frozen", False)
            else get_project_root() / "release/steward_voice")


def open_capture(assets):
    exe = assets / "VoxDuplex.exe"
    meta = json.loads((assets / "duplex_manifest.json").read_text("utf-8"))
    if meta.get("protocol") != 1 or exe.is_symlink() or hashlib.sha256(exe.read_bytes()).hexdigest() != meta.get("sha256"):
        raise RuntimeError("回声消除组件校验失败")
    return subprocess.Popen([str(exe), "stream"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class CommandCapture:
    """PortAudio-like lifetime; PCM stays in the recorder, never in a second ASR pipeline."""
    def __init__(self, accept, notify):
        self.accept, self.notify = accept, notify
        self.process = None
        self.reader = None
        self.closing = threading.Event()
        self.ready = threading.Event()
        self.lock = threading.Lock()

    def start(self):
        def timeout():
            with self.lock:
                if self.closing.is_set() or self.ready.is_set():
                    return
                self.closing.set()
                self._terminate()
            self.notify(False)
        timer = threading.Timer(4, timeout)
        timer.daemon = True
        def read():
            process = None
            try:
                process = open_capture(voice_assets())
                with self.lock:
                    self.process = process
                    if self.closing.is_set():
                        return
                if process.stdout.readline(64) != HEADER:
                    return
                while not self.closing.is_set():
                    block = process.stdout.read(1024)
                    if len(block) != 1024:
                        break
                    self.accept(block)
                    if not self.ready.is_set():
                        with self.lock:
                            if self.closing.is_set():
                                return
                            self.ready.set()
                        timer.cancel()
                        self.notify(True)
            except (OSError, ValueError, RuntimeError, KeyError):
                pass
            finally:
                timer.cancel()
                with self.lock:
                    failed = not self.closing.is_set()
                    self.closing.set()
                    self._terminate()
                if failed:
                    self.notify(False)
                if process:
                    process.wait()
                    process.stdin.close()
                    process.stdout.close()

        self.reader = threading.Thread(target=read, name="VoxAI-CommandAEC", daemon=True)
        timer.start()
        self.reader.start()

    def _terminate(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def stop(self):
        with self.lock:
            self.closing.set()
            self._terminate()  # Only our own ephemeral capture helper. No wait on Tk.

    close = stop
