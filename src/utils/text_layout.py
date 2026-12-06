"""多行排版工具：长文本折行为尽量等长的多行（HUD 与悬浮球气泡共用）

规则：
- 换行与连续空白先归一化为单个空格
- 每行不超过 line_max 字，且各行尽量等长（每行前按剩余行数重算目标行长）
- 断点优先标点/空格（行尾 ±4 范围内）
- 全文超过 text_max 字截断不显示

不分行直接把长文本塞给标签会把窗口撑得比屏幕宽，圆角被挤出屏幕外，
看起来就是四角变方的通栏长条（HUD 长答案的生产事故）。
"""
import math
import re

LINE_MAX = 20      # 单行上限字数
TEXT_MAX = 500     # 显示上限字数，超出截断
# 断行时优先在这些字符后断开
BREAK_CHARS = frozenset("，。、；：！？,.;:?! \t")


def wrap_text(text: str, line_max: int = LINE_MAX, text_max: int = TEXT_MAX,
              max_lines: int | None = None) -> list:
    """Wrap text and visibly mark every character/line truncation."""
    normalized = re.sub(r"\s+", " ", (text or "").strip())
    truncated = len(normalized) > text_max
    text = normalized[:text_max]
    n = len(text)
    lines = []
    pos = 0
    while pos < n:
        remaining = n - pos
        rows_left = max(1, math.ceil(remaining / line_max))
        ln = math.ceil(remaining / rows_left)
        end = min(pos + ln, n)
        if end < n:
            for j in range(end, max(pos + 1, end - 4), -1):
                if text[j - 1] in BREAK_CHARS:
                    end = j
                    break
        lines.append(text[pos:end])
        pos = end
    lines = lines or [""]
    if max_lines is not None and max_lines > 0 and len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    if truncated:
        tail = lines[-1].rstrip("…")
        lines[-1] = tail[:max(0, line_max - 1)] + "…"
    return lines
