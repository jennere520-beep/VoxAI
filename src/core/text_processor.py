"""文本后处理模块：口癖过滤、记忆应用、基础标点、歧义检测

说明：原"场景"规则（语气替换/分段/标点风格）已退役，语境适配改由
场景模式（professions）+ 在线 LLM 完成；本模块只做离线兜底处理。
"""
import re
from typing import List, Tuple

from utils.memory_store import apply_memory


class TextProcessor:
    """对识别结果进行后处理"""

    # 只把无语义的语气音当作口癖；“这个/然后/吧”等常常承载真实含义，不能全局删除。
    _REPEATED_LEADING = re.compile(
        r"^(?:(?:那个){2,}|(?:这个){2,}|(?:就是){2,}|(?:然后){2,})[，。；：？！、,\s]*"
    )
    _LEADING_FILLERS = re.compile(r"^(?:[嗯啊呃][，。；：？！、,\s]*)+")
    _ISOLATED_FILLERS = re.compile(
        r"(?P<left>[，。；：？！、,\s])(?:嗯|啊|呃)(?=[，。；：？！、,\s]|$)"
    )
    _SPACE_RE = re.compile(r"\s+")
    _COMMA_RE = re.compile(r"[，,]+")

    # 简单歧义模式（用于高亮提示）
    AMBIGUITY_PATTERNS = [
        ("苹果", "可能指水果或 Apple 品牌"),
        ("东西", "可能指物品或方向"),
        ("方便", "可能指便利或洗手间"),
        ("地道", "可能指正宗或地下通道"),
        ("大意", "可能指主要意思或粗心"),
    ]

    def __init__(self, scene: str = "通用"):
        # scene 参数保留兼容，不再影响处理逻辑（模式语境走 LLM）
        self.scene = scene

    def set_scene(self, scene: str) -> None:
        self.scene = scene

    def process(self, text: str, memory: dict = None, *, preserve_content=False) -> Tuple[str, List[Tuple[int, int, str]]]:
        """
        对文本进行完整后处理
        返回: (处理后的文本, 歧义位置列表)
        """
        if not text:
            return "", []

        # 1. 清理空格与特殊标记
        text = self._normalize(text) if not preserve_content else text.strip()

        # 2. 口癖过滤
        # In F6 the selected prompt, not this preprocessor, decides which
        # pauses or repetitions the model should clean up.
        if not preserve_content:
            text = self._remove_fillers(text)

        # 3. 基础标点
        if not preserve_content or not text.endswith(("”", "’")):
            text = self._auto_punctuate(text)

        # 4. 应用用户记忆
        if memory:
            text = self._apply_memory(text, memory)

        # 5. 歧义检测
        ambiguities = self._detect_ambiguity(text)

        return text, ambiguities

    def _normalize(self, text: str) -> str:
        # 去掉首尾空白
        text = text.strip()
        # 全角标点转换：把英文标点转成中文标点
        replacements = {
            ',': '，',
            '.': '。',
            '?': '？',
            '!': '！',
            ':': '：',
            ';': '；',
            '(': '（',
            ')': '）',
        }
        for eng, chn in replacements.items():
            text = text.replace(eng, chn)
        # 合并连续标点
        text = re.sub(r'[，。；：？！]+(?=[，。；：？！])', '', text)
        return text

    def _remove_fillers(self, text: str) -> str:
        text = self._REPEATED_LEADING.sub("", text)
        text = re.sub(r"[嗯啊呃]+", "", text)
        text = self._LEADING_FILLERS.sub("", text)
        text = self._ISOLATED_FILLERS.sub(r"\g<left>", text)
        text = self._SPACE_RE.sub(" ", text).strip()
        text = self._COMMA_RE.sub("，", text)
        # 句首游离标点全剥（含识别器偶尔吐出的"。"/"."）：永远不是合法中文开头
        text = re.sub(r'^[。！？；：，、.!?;:\s]+', '', text)
        text = re.sub(r'[，,、]+$', '', text)
        return text

    def _auto_punctuate(self, text: str) -> str:
        """句末无标点时补句号（详细断句交给在线整理）"""
        if not text:
            return text
        if text[-1] not in '。！？.!?~～…—""''」』)）':
            text += '。'
        return text

    def _apply_memory(self, text: str, memory: dict) -> str:
        # 标点不敏感替换（"平果" 可命中 "平，果"）
        return apply_memory(text, memory)

    def _detect_ambiguity(self, text: str) -> List[Tuple[int, int, str]]:
        results = []
        for word, explanation in self.AMBIGUITY_PATTERNS:
            start = 0
            while True:
                pos = text.find(word, start)
                if pos == -1:
                    break
                results.append((pos, pos + len(word), explanation))
                start = pos + 1
        return results
