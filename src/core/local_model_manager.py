"""Whisper 本地模型下载、结构化状态与安全删除。"""
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from utils.paths import ensure_dir

ModelState = Literal[
    "missing", "partial", "ready", "downloading", "deleting", "current"
]
_OPERATIONS: dict[str, ModelState] = {}
_OPERATION_LOCK = threading.Lock()


@dataclass(frozen=True)
class LocalModelStatus:
    name: str
    state: ModelState
    size_bytes: int
    active: bool = False

    @property
    def ready(self) -> bool:
        return self.state in {"ready", "current"}

    @property
    def exists(self) -> bool:
        return self.size_bytes > 0


def cache_root() -> Path:
    root = ensure_dir("models") / "whisper"
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _repo_id(model_name: str) -> str:
    from faster_whisper.utils import _MODELS
    return _MODELS.get(model_name, model_name)


def model_cache_dir(model_name: str) -> Path:
    repo = _repo_id(model_name).strip().strip("/")
    if "/" not in repo:
        raise ValueError(f"未知模型名称: {model_name}")
    return cache_root() / ("models--" + repo.replace("/", "--"))


def _cache_size(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except FileNotFoundError:
            pass
    return total


def set_model_operation(model_name: str, state: ModelState | None) -> None:
    if state is not None and state not in {"downloading", "deleting"}:
        raise ValueError("operation state must be downloading or deleting")
    with _OPERATION_LOCK:
        if state is None:
            _OPERATIONS.pop(model_name, None)
        else:
            _OPERATIONS[model_name] = state


def model_status(model_name: str, active: bool = False) -> LocalModelStatus:
    folder = model_cache_dir(model_name)
    with _OPERATION_LOCK:
        operation = _OPERATIONS.get(model_name)
    if not folder.exists():
        return LocalModelStatus(model_name, operation or "missing", 0, active=False)
    size = _cache_size(folder)
    complete = False
    try:
        revision = (folder / "refs" / "main").read_text(encoding="utf-8").strip()
        snapshot = folder / "snapshots" / revision
        complete = (snapshot / "model.bin").exists() and (snapshot / "config.json").exists()
    except (OSError, UnicodeError):
        pass
    state: ModelState = operation or ("current" if complete and active else ("ready" if complete else "partial"))
    return LocalModelStatus(model_name, state, size, active=bool(complete and active))


def download_local_model(
        model_name: str,
        progress: Callable[[str], None] = lambda _message: None) -> Path:
    """下载到应用缓存；huggingface_hub 会自动续传已存在的不完整缓存。"""
    progress(f"正在下载/修复 {model_name}，请勿关闭程序…")
    from faster_whisper.utils import download_model
    result = download_model(model_name, cache_dir=str(cache_root()))
    status = model_status(model_name)
    if not status.ready:
        raise RuntimeError("下载结束但模型缓存仍不完整")
    progress(f"{model_name} 下载完成")
    return Path(result)


def delete_local_model(model_name: str) -> int:
    """只删除选中模型的精确缓存目录，返回释放的字节数。"""
    root = cache_root()
    target = model_cache_dir(model_name).resolve()
    if target.parent != root or not target.name.startswith("models--"):
        raise ValueError("拒绝删除缓存根目录之外的路径")
    if not target.exists():
        return 0
    size = model_status(model_name).size_bytes
    shutil.rmtree(target)
    return size