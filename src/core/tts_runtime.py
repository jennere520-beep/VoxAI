"""Load an unmodified, verified TTS library in its own module namespace."""
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys

from utils.paths import get_project_root


def load_edge_tts():
    root = (Path(sys._MEIPASS) / "tts_runtime" if getattr(sys, "frozen", False)
            else Path(os.environ.get("VOXAI_TTS_ASSETS", str(get_project_root() / "release/tts_runtime"))))
    try:
        manifest = json.loads((root / "runtime_manifest.json").read_text("utf-8"))
        if manifest["version"] != "7.3.1":
            raise ValueError("Unsupported TTS runtime version")
        for relative, digest in manifest["files"].items():
            path = root / relative
            if (not path.resolve(strict=True).is_relative_to(root.resolve(strict=True)) or path.is_symlink()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
                raise ValueError("TTS runtime verification failed")
        namespace = "_voxai_edge_tts_731"
        if namespace not in sys.modules:
            spec = importlib.util.spec_from_file_location(namespace, root / "edge_tts/__init__.py",
                                                         submodule_search_locations=[str(root / "edge_tts")])
            module = importlib.util.module_from_spec(spec)
            sys.modules[namespace] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(namespace, None)
                raise
        return sys.modules[namespace]
    except (OSError, ValueError, KeyError, ImportError, AttributeError):
        logging.getLogger("voice_input").warning("Online TTS compatibility runtime unavailable; offline voice remains available")
        return None
