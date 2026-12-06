"""Private, persistent Everything index, queried through its official bounded CLI.

No service/startup installation, network server, document-content reading or
shell evaluation. The engine watches filesystem changes and persists its DB.
"""
from dataclasses import dataclass
import atexit
import csv
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid

from core.disk_inventory import _safe_path


@dataclass(frozen=True)
class IndexBatch:
    paths: tuple
    partial: bool = False


def fixed_drives():
    if os.name != "nt":
        return ()
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return tuple(Path(chr(65 + n) + ":\\") for n in range(26)
                 if mask & (1 << n) and ctypes.windll.kernel32.GetDriveTypeW(chr(65 + n) + ":\\") == 3)


class FilenameIndex:
    def __init__(self, runtime, state):
        self.runtime, self.state = Path(runtime), Path(state)
        self.instance = "VoxAIFileIndex-" + hashlib.sha256(str(self.state).casefold().encode()).hexdigest()[:12]
        self._lock = threading.Lock()
        self._process = None
        self._closed = False
        self._verified = False
        self._initializing = True
        atexit.register(self.close)

    def _verify(self):
        if self._verified:
            return
        meta = json.loads((self.runtime / "runtime_manifest.json").read_text("utf-8"))
        for name in ("Everything.exe", "es.exe"):
            path = self.runtime / name
            if not _safe_path(path) or hashlib.sha256(path.read_bytes()).hexdigest() != meta["files"][name]:
                raise OSError("本机文件索引组件缺失或校验失败")
        self._verified = True

    def _ensure(self):
        self._verify()
        if self._closed:
            raise OSError("文件索引已关闭")
        if self._process is not None and self._process.poll() is None:
            return
        # Never silently trigger an elevation prompt or install a system service.
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise OSError("全盘 NTFS 索引需要已有的管理员运行权限；本次未自动提权")
        self.state.mkdir(parents=True, exist_ok=True)
        if not _safe_path(self.state):
            raise OSError("索引数据目录不可用")
        ini = self.state / "index.ini"
        if ini.exists() and not _safe_path(ini):
            raise OSError("索引配置不能是链接")
        if not ini.exists():
            ini.write_text("[Everything]\napp_data=0\nrun_as_admin=0\nrun_in_background=1\n"
                       "show_tray_icon=0\ncheck_for_updates_on_startup=0\n"
                       "http_server_enabled=0\netp_server_enabled=0\n"
                       "search_history_enabled=0\nrun_history_enabled=0\n"
                       "auto_include_fixed_volumes=1\nauto_include_removable_volumes=0\n"
                       "auto_remove_offline_ntfs_volumes=1\nindex_size=0\n"
                       "index_date_modified=1\nfast_date_modified_sort=1\nmax_threads=2\n",
                           encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        self._process = subprocess.Popen([str(self.runtime / "Everything.exe"), "-instance", self.instance,
            "-config", str(ini), "-db", str(self.state / "files.db"), "-startup"],
            cwd=str(self.runtime), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, shell=False, creationflags=flags)
        self._initializing = True

    def query(self, pattern, cancelled=lambda: False, maximum=1000, *, syntax="regex", match_path=False,
              directories=False):
        # One lookup at a time; a superseded query never queues unbounded work.
        while not self._lock.acquire(timeout=.05):
            if cancelled() or self._closed:
                return IndexBatch((), True)
        output = process = None
        try:
            if cancelled():
                return IndexBatch((), True)
            self._ensure()
            output = self.state / ("query-" + uuid.uuid4().hex + ".csv")
            # A fresh all-drive build is allowed to take longer than a warm
            # lookup. Still cancellable every 80 ms; never block the UI thread.
            deadline = time.monotonic() + (180 if self._initializing else 35)
            while True:
                arguments = [str(self.runtime / "es.exe"), "-instance", self.instance,
                    "-timeout", "25000", "-n", str(maximum + 1), "-no-case",
                    "-match-path" if match_path else "-no-match-path",
                    "/ad" if directories else "/a-d", "-sort", "date-modified-descending", "-full-path-and-name", "-no-header",
                    "-export-csv", str(output)]
                # ES parses its raw Windows command line and preserves regex quotes.
                # list2cmdline would backslash-escape embedded quotes a second time.
                expression = pattern.replace('"', r'\x22').replace('\r', '').replace('\n', '')
                command = subprocess.list2cmdline(arguments)
                if syntax == "native":
                    command += " " + pattern
                elif syntax == "regex":
                    command += ' -regex "' + expression + '"'
                else:
                    raise ValueError("Unsupported index query syntax")
                process = subprocess.Popen(command,
                    shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                while True:
                    try:
                        _stdout, _stderr = process.communicate(timeout=.08)
                        break
                    except subprocess.TimeoutExpired:
                        if cancelled() or self._closed or time.monotonic() > deadline:
                            process.terminate()
                            process.communicate(timeout=2)
                            if cancelled() or self._closed:
                                return IndexBatch((), True)
                            raise OSError("索引仍在建立或查询超时，请稍后再试")
                if process.returncode == 0:
                    break
                if time.monotonic() > deadline or self._process.poll() is not None:
                    raise OSError(f"本机索引暂不可用（代码 {process.returncode}），未将未完成搜索当成没有文件")
                if cancelled():
                    return IndexBatch((), True)
                time.sleep(.12)
            if not output.is_file() or not _safe_path(output):
                raise OSError("索引没有返回有效结果")
            with output.open("r", encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
            paths = tuple(Path(row[0]) for row in rows if row and row[0])
            self._initializing = False
            return IndexBatch(paths[:maximum], len(paths) > maximum)
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
            if output is not None and output.is_file() and not output.is_symlink():
                output.unlink()  # Only the uniquely named CSV created by this query.
            self._lock.release()

    def close(self):
        self._closed = True
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            try:
                subprocess.run([str(self.runtime / "es.exe"), "-instance", self.instance, "-exit"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    shell=False, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                pass  # Never terminate another Everything instance or delete its DB.
