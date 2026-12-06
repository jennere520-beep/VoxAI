"""记忆学习存储模块"""
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional

from utils.paths import ensure_dir

# 标点与空白（中英文），记忆匹配时忽略它们
_PUNCT_CLASS = r"[\s，。；：？！、,.!?;:~～…—\-]"
_STRIP_CHARS = " \t\r\n，。；：？！、,.!?;:~～…—-"


def memory_pattern(original: str) -> "re.Pattern":
    """把记忆原文编译成正则：字符之间允许出现任意标点/空白。
@lru_cache(maxsize=512)

    例如原文 "平果" 可匹配 "平果"、"平，果"、"平。果"。
    """
    body = (_PUNCT_CLASS + "*").join(re.escape(c) for c in original)
    return re.compile(body)


def apply_memory(text: str, memory: Dict[str, str]) -> str:
    """按记忆做标点不敏感替换（按原文长度降序，避免短匹配覆盖长匹配）"""
    for original, corrected in sorted(memory.items(), key=lambda x: len(x[0]), reverse=True):
        key = original.strip(_STRIP_CHARS)
        if not key:
            continue
        text = memory_pattern(key).sub(lambda _m: corrected, text)
    return text


class MemoryStore:
    """存储用户对识别结果的修正，用于后续自动替换"""

    def __init__(self, memory_file: Optional[Path] = None):
        if memory_file is None:
            self.memory_file = ensure_dir("config") / "memory.json"
        else:
            self.memory_file = Path(memory_file)
        self.memory_file.parent.mkdir(parents=True, exist_ok=True)
        self._data: Dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if self.memory_file.exists():
            try:
                raw = self.memory_file.read_text(encoding='utf-8').strip()
                if not raw:
                    # 空文件视为无记忆，不算错误
                    self._data = {}
                    return
                self._data = json.loads(raw)
                if not isinstance(self._data, dict):
                    self._data = {}
            except Exception as e:
                print(f"[MemoryStore] 加载记忆失败: {e}")
                self._data = {}

    def save(self) -> None:
        try:
            with open(self.memory_file, 'w', encoding='utf-8') as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[MemoryStore] 保存记忆失败: {e}")

    def remember(self, original: str, corrected: str) -> None:
        """记录一条修正。两端标点/空白会被剥离，保证后续匹配不受标点影响。"""
        original = original.strip(_STRIP_CHARS)
        corrected = corrected.strip(_STRIP_CHARS)
        if original and corrected and original != corrected:
            self._data[original] = corrected
            self.save()

    def apply(self, text: str) -> str:
        """将记忆中的修正应用到文本（标点不敏感）"""
        return apply_memory(text, self._data)

    def remove(self, original: str) -> None:
        if original in self._data:
            del self._data[original]
            self.save()

    def clear(self) -> None:
        self._data.clear()
        self.save()

    def get_all(self) -> Dict[str, str]:
        return dict(self._data)
