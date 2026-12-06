"""An opt-in, Windows-only text model, separate from ASR and online tools."""
from __future__ import annotations

import os
import hashlib
import html
import json
from difflib import SequenceMatcher
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time

import requests

from core.abort_watch import AbortedByUser, call_with_cancel
from core.correction_memory import _pinyin_of
from core.text_refiner import LANG_NAMES, TextRefiner


MODEL_FILE = "Qwen3.5-0.8B-Q4_K_M.gguf"
MODEL_ALIAS = "voxai-local-text"
ENGINE_LABELS = {"online": "在线模型", "local": "本地快速模型"}
COMMAND_ENGINE_LABELS = {"inherit": "跟随整理 / 翻译", **ENGINE_LABELS}
LANGUAGES = {"en": "English", "zh": "Simplified Chinese"}
MAX_CHARS = 500
IDLE_SECONDS = 180
REFINE_CACHE_MIB = 96
FIRST_REFINE_BUDGET = 4.5  # short F6 jobs, including a not-yet-ready worker
CONTEXT_TOKENS, OUTPUT_TOKENS = 3072, 1024

_NUMBERS = re.compile(r"(?<![A-Za-z0-9])\d+(?:[.:]\d+)*(?![A-Za-z0-9])")
_CJK = re.compile(r"[\u3400-\u9fff]+")
_DIGITS = "零〇一二两三四五六七八九十百千万亿"
_LIGHT_PUNCT = "，。；、！？：,.!?;:"
_TIME_AND_NEGATION = re.compile(r"今天|昨天|明天|后天|前天|今早|今晚|上午|下午|凌晨|中午|周[一二三四五六日天]|"
                                r"不|别|未|勿|没|禁止|避免|仅限|无须|必须")
_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"')
_HESITATION = re.compile(r"(?:(?:[嗯呃啊呢]{1,8}|那个|就是)[，,、。；;\s]*)+")
_REMOVE = re.compile(r"去除|剔除|删除|清理|删掉|消除|去掉")
_KEEP = re.compile(r"保留|逐字|(?:不|不要|不得|禁止)(?:去除|剔除|删除|清理|删掉|消除|去掉)|不删")
_PAUSES = re.compile(r"语气词|停顿|口头禅|口癖")
_REPEATS = re.compile(r"重复|口吃|赘字")
_SCOPED_KEEP = re.compile(r"惊讶|感叹|有(?:实际|明确|实质)?(?:含义|意义)|有语义|表示[^，。；]{1,12}的语气词")
_REORDER = re.compile(r"(?:微调|调整|重排|整理)语序|语句重组|碎片合并|合并.{0,8}碎片")
_VERBATIM = re.compile(r"逐字(?:保留|转写|照录)|(?:禁止|不要|不得|不可)(?:调整|改变|改动|重排)语序|只(?:改|调整|添加)标点")
_TOPIC = r"[这那][个份项本件张段次条封][\u4e00-\u9fff]{1,8}?"
_PERSON = r"(?:我们|你们|他们|她们|我|你|他|她)"
_TIME_FRONT = re.compile(r"(?:今天|昨天|明天|后天|前天|今早|今晚|星期[一二三四五六日天]|周[一二三四五六日天])"
                         r"(?:早上|上午|中午|下午|晚上|凌晨)?(?:\d{1,2}(?:点(?:\d{1,2}分?)?|:\d{2}))?")
_HARD_CLAUSE = re.compile(r"([。！？!?；;\n]+)")
_TERM_QUOTE = r"[「“]([\w.\-/ ]{1,26})[」”]"
_TERM_LITERAL = _TERM_QUOTE.replace("(", "(?:", 1)
_TONE_CUE = re.compile(r"然后呢|后来呢|结果呢|接下来呢|哎呀|哎哟|哦吼|哇塞|唉|哎")
_BREAK = "，,。.!！?？；;：:\n"
_INTENSIFIER = re.compile(r"非常|特别|十分|很|太|真|太过|格外")
_NEW_TOPIC = re.compile(r"(?:^|(?<=[，,。！？?！；;\n]))(?P<question>(?:(?:你|您)(?:自己)?(?:觉得|看))?"
                        r"(?:是不是|对不对|有没有|行不行)[^，,。！？?！；;：:“”\n]{0,16}?)"
                        r"(?P<transition>另外(?:我们|我|你)(?:说|问|想|还要|再说)(?!的))")
_REQUEST_END = re.compile(r"(?:^|(?<=[。！？?!；;\n]))(?P<request>(?:你们?|您)(?:能不能|可不可以|愿不愿意)"
                          r"[^，,。！？?!；;：:“”\n]{1,32}(?:[，,](?:再|顺便|同时|也)"
                          r"[^，,。！？?!；;：:“”\n]{1,24}){0,2})[，,]"
                          r"(?=(?:好吧|行吧|那好|对了)[，,](?:我|你|您|咱|大家))")
# Valid ordinal compounds (上上次/下下周) are not stutters. Conversely a
# restarted deictic time phrase just before its subject remains ONE time.
_DEICTIC_RESTART = re.compile(r"(?P<when>[前后上下这那]一[次回])(?:[，, \t]*(?P=when))+(?=我|你|您|他|她|咱|大家)")
_RELATIVE_TIME = re.compile(r"(?P<direction>[上下])(?P=direction)(?:一?个)?(?:次|回|周|星期|月|季度|学期|届|年度|赛季)")
_ADVERB_ACTION = re.compile(r"((?:我|他|她|我们|他们|她们)(?:只是|才|刚)?(?:粗略|简单|初步|仔细))的"
                            r"((?:测试|调试|检查|核对|测量|查看|试验)(?:和(?:测试|调试|检查|核对|测量|查看|试验))?)"
                            r"的(?=就(?:出现|发现|看到|遇到|查到|找到))")


def _intonation(source, result):
    """Use bounded textual evidence, not guessed audio prosody. Leave direct quotes literal."""
    def cues(text):
        quoted = [m.span() for m in _QUOTED.finditer(text)]
        return [m for m in _TONE_CUE.finditer(text)
                if not any(left <= m.start() < right for left, right in quoted)]
    heard, kept = cues(source), cues(result)
    # A completed yes/no alternative followed by an explicit topic change:
    # only insert punctuation; never infer a question inside reported text.
    if not any(ch in source for ch in '“「『《‘"') and ("另外" in source or _REQUEST_END.search(source)):
        original = {m[0] for m in _NEW_TOPIC.finditer(source)}
        result = _NEW_TOPIC.sub(lambda m: m["question"] + "？" + m["transition"] if m[0] in original else m[0], result)
        requests = {m["request"] for m in _REQUEST_END.finditer(source)}
        result = _REQUEST_END.sub(lambda m: m["request"] + "？" if m["request"] in requests else m[0], result)
        kept = cues(result)
    if not heard or [m[0] for m in heard] != [m[0] for m in kept]:
        return result
    for raw, edited in reversed(list(zip(heard, kept))):
        left = source[:raw.start()].rstrip()
        if left and left[-1] not in _BREAK:  # a quoted word, name or a lexical compound
            continue
        right = source[raw.end():].lstrip()
        end = re.match(r"[，,。.!！?？；;]*", right)[0]
        rest = right[len(end):].lstrip()
        mark = ""
        if raw[0].endswith("呢"):
            if "？" in end or "?" in end or not rest:
                mark = "？"
            elif end and re.match(r"(?:结果|可是|但是|却|就有时候|什么也没|没下文)", rest):
                mark = "？"  # Independent rhetorical turn followed by the outcome.
            elif rest and (not end or (end in {"，", ","} and
                           re.match(r"(?:我[们]?|你[们]?|他[们]?|她[们]?|咱们)就", rest))):
                # e.g. "然后呢我们就回家了": not a stand-alone follow-up question.
                spot = edited.end()
                if result[spot:spot + 1] in ("?", "？"):
                    result = result[:spot] + end + result[spot + 1:]
        elif (not right or end) and not ("？" in end or "?" in end):
            mark = "！"
        if mark:
            spot = edited.end()
            stop = spot + len(re.match(r"[，,。.!！?？；;]*", result[spot:])[0])
            result = result[:spot] + mark + result[stop:]
    return re.sub(r"[，、]+([。！？])\Z", r"\1", result)


def _letters(text):
    """Remove only editable punctuation. Keep symbols within technical tokens."""
    positions = []
    for index, ch in enumerate(text):
        left, right = text[index - 1:index] if index else "", text[index + 1:index + 2]
        if ch in _LIGHT_PUNCT and not (left.isascii() and left.isalnum()
                                        and right.isascii() and right.isalnum()):
            continue
        if ch.isspace() and not (left.isascii() and left.isalnum()
                                 and right.isascii() and right.isalnum()):
            continue
        positions.append(index)
    return "".join(text[i] for i in positions), positions


def _cleanup_requested(function, scene):
    """Authorize only cleanup requested by the selected shared prompts."""
    def permission(topic):
        for prompt in (function, scene):
            votes = [clause for clause in re.split(r"[，。；\n]", prompt) if topic.search(clause)]
            if any(_KEEP.search(clause) and not _SCOPED_KEEP.search(clause) for clause in votes):
                return False
            if any((remove := _REMOVE.search(clause))
                   and (not (keep := _KEEP.search(clause))
                        or _SCOPED_KEEP.search(clause) and remove.start() < keep.start())
                   for clause in votes):
                return True
        return False
    return permission(_PAUSES), permission(_REPEATS)


def _permitted_cleanup(source, original, positions, start, end, cleanup):
    """Validate a model-proposed deletion without deleting from the source ourselves."""
    left, right = positions[start], positions[end - 1] + 1
    if any(match.start() < right and left < match.end() for match in _QUOTED.finditer(source)):
        return False
    removed = source[left:right]
    if removed in ("上", "下") and any(m.start() <= left < m.start() + 2 for m in _RELATIVE_TIME.finditer(source)):
        return False
    if cleanup[0] and _HESITATION.fullmatch(removed):
        if removed == "呢" and source[:left].endswith(("然后", "后来", "结果", "接下来")):
            return False
        if re.fullmatch(r"[嗯呃]+|[啊]{2,}", removed) and source[right:right + 1] not in {"！", "!", "？", "?"}:
            return True
        left_sep = left == 0 or source[left - 1] in _LIGHT_PUNCT + " \t\r\n"
        right_sep = right == len(source) or source[right] in _LIGHT_PUNCT + " \t\r\n"
        # ASR sometimes attaches an isolated initial "嗯，那个" to the next
        # word. An ordinary adjacent "那个文件" remains content.
        hesitation_lead = left == 0 and re.match(r"[嗯呃]+[，,\s]+", removed) and re.match(
            r"今天|明天|昨天|后天|我们|我|他们|这次", source[right:])
        attached = re.fullmatch(r"[啊呢](?:[，,、\s]+(?:那个|嗯|呃))*", removed)
        return bool((left_sep and (right_sep or hesitation_lead))
                    or (attached and source[right:right + 1] in {"，", ",", "、"}))
    span = end - start
    # Longer *exact* adjacent runs are well attested if a clause boundary
    # separates the two instances. Do not collapse deliberate intensification.
    before = start >= span and original[start - span:start] == original[start:end]
    after = original[end:end + span] == original[start:end]
    separated = ((before and any(ch in _LIGHT_PUNCT for ch in source[positions[start - 1] + 1:left]))
                 or (after and any(ch in _LIGHT_PUNCT for ch in source[right:positions[end]])))
    return (cleanup[1] and (span <= 10 or separated) and _CJK.fullmatch(original[start:end])
            and not _TIME_AND_NEGATION.search(original[start:end])
            and not (set(_DIGITS) & set(original[start:end]))
            and not _INTENSIFIER.fullmatch(original[start:end]) and (before or after))


def _term_choices(function, scene):
    """Read explicit correction examples from the saved prompt, not the utterance."""
    options = {}
    for prompt in (scene, function):
        for good, rest in re.findall(_TERM_QUOTE + r"\s*而非\s*(" + _TERM_LITERAL +
                                     r"(?:\s*(?:或|、)\s*" + _TERM_LITERAL + r"(?!\s*而非)){0,4})", prompt):
            for bad in re.findall(_TERM_QUOTE, rest):
                if bad != good:
                    options[bad] = good
        for left, good in re.findall(r"((?:" + _TERM_LITERAL
                                    + r"\s*){1,4})(?:必须理解为|理解为|改为|纠正为)\s*" + _TERM_QUOTE, prompt):
            for bad in re.findall(_TERM_QUOTE, left):
                if bad != good:
                    options[bad] = good
    return tuple(sorted(options.items(), key=lambda item: -len(item[0])))[:64]


def _scoped_required_terms(scene):
    """Compile 'must interpret as' examples only when the prompt supplies a scope."""
    scope = re.findall(r"(?:在涉及|当前话题属于)([^；。\n]{2,100}?)等(?:工程)?场景", scene)
    cues = {hint for phrase in scope for word in phrase.split("、")
            if (hint := word.strip()) and len(hint) >= 2}
    if not cues:
        return (), ()
    cues |= {word[:2] for word in cues if len(word) in (4, 5) and _CJK.fullmatch(word)}
    cues.update(re.findall(r"(?<![A-Za-z])[A-Z]{2,6}(?![A-Za-z])", scene))
    required = {}
    for left, good in re.findall(r"((?:" + _TERM_LITERAL +
                                 r"\s*){1,4})必须理解为\s*" + _TERM_QUOTE, scene):
        for bad in re.findall(_TERM_QUOTE, left):
            if (bad != good and not (_NUMBERS.search(bad) or _NUMBERS.search(good)
                                    or _TIME_AND_NEGATION.search(bad) or _TIME_AND_NEGATION.search(good))):
                required[bad] = good
    return tuple(sorted(cues)), tuple(sorted(required.items(), key=lambda item: -len(item[0])))[:24]


def _apply_required_terms(text, cues, required):
    parts = _HARD_CLAUSE.split(text)
    quote_spans = [(match.start(), match.end()) for match in _QUOTED.finditer(text)]
    starts, offset = [], 0
    for piece in parts:
        starts.append(offset)
        offset += len(piece)
    replacements = dict(required)
    pattern = "|".join(re.escape(key) for key in replacements)
    for i in range(0, len(parts), 2):
        part = parts[i]
        if not any(cue in part for cue in cues):
            continue
        # Quoted words are literal. Replace only the exact example that the
        # selected prompt marks mandatory, and only once per occurrence.
        def correction(match):
            return (match[0] if any(a < starts[i] + match.end() and starts[i] + match.start() < b
                                    for a, b in quote_spans)
                    else replacements[match[0]])

        if pattern:
            parts[i] = re.sub(pattern, correction, part)
    return "".join(parts)


def _adopt_term_choices(source, candidate, choices):
    for bad, good in choices:
        if source.count(bad) != 1 or candidate.count(good) != source.count(good) + 1:
            continue
        start = source.index(bad)
        end = start + len(bad)
        if (any(match.start() < end and start < match.end() for match in _QUOTED.finditer(source))
                or (_NUMBERS.findall(bad), _TIME_AND_NEGATION.findall(bad)) !=
                   (_NUMBERS.findall(good), _TIME_AND_NEGATION.findall(good))):
            continue
        left = _letters(source[max(0, start - 5):start])[0][-2:]
        right = _letters(source[end:end + 5])[0][:2]
        clean = _letters(candidate)[0]
        if ((len(left) == 2 and left + good in clean) or (len(right) == 2 and good + right in clean)
                or clean == good and _letters(source)[0] == bad):
            source = source[:start] + good + source[end:]
    return source


def _adopt_time_reorder(source, candidate):
    """Allow the same time to move to the front of its own simple clause."""
    parts, edited = _HARD_CLAUSE.split(source), _HARD_CLAUSE.split(candidate)
    if len(parts) != len(edited):
        return source
    for i in range(0, len(parts), 2):
        original, desired = parts[i], edited[i].lstrip()
        if (not original or _QUOTED.search(original)
                or re.search(r"不|别|未|勿|没|禁止|避免|仅限|必须|但是|而且|然后|之后|之前|如果|或者", original)
                or not (time_match := _TIME_FRONT.match(desired))):
            continue
        token = time_match[0]
        hits = list(_TIME_FRONT.finditer(original))
        if len(hits) != 1 or hits[0][0] != token or hits[0].start() == 0:
            continue
        spot = hits[0]
        if re.search(r"[，,、]", original[:spot.start()]) or _TIME_FRONT.search(desired[time_match.end():]):
            continue
        moved = token + original[:spot.start()].lstrip() + original[spot.end():]
        # The non-time wording must be identical, so moving the date cannot
        # swap the actor, target, fact or verb.
        if _letters(moved)[0] == _letters(desired)[0]:
            parts[i] = moved
    return "".join(parts)


def _tonal_boundary(source, left, right, mark):
    """May this proposed ?/! stand even if another part of the model output was unsafe?"""
    # Do not upgrade quoted/embedded text, ellipses, list separators, or break
    # an unfinished alternative. Merely seeing ?/! in the proposal proves nothing.
    if source[left:right] not in ("", "，", ",", "。", "."):
        return False
    if re.match(r"还是|或者|或是|抑或|以及|和|与", source[right:]):
        return False
    context = re.split(r"[。！？!?；;\n]", source[:left])[-1]
    if re.search(r"(?:清单|列表|示例|原话|逐字|引述|听写|输入|例句|是否).{0,24}$|"
                 r"(?:不知道|不确定|想知道|请说明|告诉我|他问|她问|有人问|请核对).{0,28}$", context):
        return False
    clause = re.split(r"[，,：:]", context)[-1].strip()
    if mark == "？":
        return bool(re.search(r"吗$|(?:对不对|好不好|行不行|能不能|是不是)$", clause)
                    or re.fullmatch(r"(?:然后|后来|结果|接下来)呢", clause)
                    or re.search(r"(?:怎么|为什么|什么|哪(?:一|里|儿|个)|谁|多少).{0,12}呢$", clause))
    if mark == "！":
        return bool(re.fullmatch(r"(?:哇(?:塞)?|哦吼|唉|哎(?:呀|哟)?|天哪|天啊|太.{1,8}了|多么.{1,8}啊)", clause))
    return False


def _guard_refine(source, candidate, cleanup=(False, False), choices=(), reorder=False):
    """Use only demonstrably safe edits; recover punctuation from unsafe rewrites."""
    source = _adopt_term_choices(source, candidate, choices)
    if reorder:
        source = _fluency_edits(source, candidate, cleanup[1])
        source = _adopt_time_reorder(source, candidate)
    original, op = _letters(source)
    edited, ep = _letters(candidate)
    alignment = SequenceMatcher(None, original, edited, autojunk=False)
    changes = alignment.get_opcodes()
    # Keep dates, negation, names and opaque tokens verbatim. Verified Chinese
    # homophones can be corrected if both sides have precisely the same length.
    safe = (_NUMBERS.findall(source) == _NUMBERS.findall(candidate)
            and _TIME_AND_NEGATION.findall(source) == _TIME_AND_NEGATION.findall(candidate)
            and _QUOTED.findall(source) == _QUOTED.findall(candidate))
    substitutions, vetted_deletions = 0, []
    for tag, i, j, k, l in changes:
        if tag == "equal":
            continue
        pure_pause = (i < j and _HESITATION.fullmatch(source[op[i]:op[j - 1] + 1]))
        if (tag == "delete" or tag == "replace" and pure_pause) and _permitted_cleanup(source, original, op, i, j, cleanup):
            vetted_deletions.append((i, j))
            if tag == "delete":
                continue
        elif tag in {"delete", "replace"} and i < j and j - i <= 24:
            # A diff may group a verified pause/stutter with an unsafe rewrite.
            # Keep the substantive words; salvage only the separable subspans.
            at = i
            while at < j:
                accepted = 0
                for width in range(min(5, j - at), 0, -1):
                    atom = original[at:at + width]
                    pause = bool(_HESITATION.fullmatch(source[op[at]:op[at + width - 1] + 1]))
                    rooted = (i >= width and original[i - width:i] == atom and
                              (at - i) % width == 0 and original[i:at] == atom * ((at - i) // width))
                    repeated = (bool(re.fullmatch(r"[\u3400-\u9fff]+", atom))
                                and (original[at + width:at + width * 2] == atom or rooted)
                                and atom * 2 not in edited)
                    if ((pause or repeated) and not (pause and atom in edited[k:l])
                            and _permitted_cleanup(source, original, op, at, at + width, cleanup)):
                        accepted = width
                        vetted_deletions.append((at, at + width))
                        break
                at += accepted or 1
        before, after = original[i:j], edited[k:l]
        substitutions += j - i
        if (tag != "replace" or not 1 <= j - i == l - k <= 3
                or not (_CJK.fullmatch(before) and _CJK.fullmatch(after))
                or any(ch in _DIGITS + "不上下无勿未没别非正负" for ch in before + after)
                or not (sound := _pinyin_of(before)) or sound != _pinyin_of(after)):
            safe = False
    if safe and substitutions <= max(1, min(5, len(original) // 14)):
        # A model sometimes changes the sentence's intent just by dropping ?.
        if re.findall(r"[?？]", source) and len(re.findall(r"[?？]", source)) != len(re.findall(r"[?？]", candidate)):
            safe = False
        if safe:
            return _intonation(source, candidate) if reorder else candidate

    # An unsafe rewrite may still contain an obvious boundary within a shared
    # run. Copy only new punctuation between two unchanged Chinese characters.
    insertions, removed_indexes = {}, set()
    locked_quotes = [(match.start(), match.end()) for match in _QUOTED.finditer(source)]
    suffix = ""
    for block in alignment.get_matching_blocks():
        # Both neighbors of a proposed internal boundary must be unchanged.
        for offset in range(1, block.size):
            i, k = block.a + offset, block.b + offset
            if not _CJK.fullmatch(original[i - 1:i + 1]):
                continue
            if any(start <= op[i - 1] < end or start <= op[i] < end for start, end in locked_quotes):
                continue
            gap = candidate[ep[k - 1] + 1:ep[k]].strip()
            previous = source[op[i - 1] + 1:op[i]]
            if reorder and gap in ("？", "！", "?", "!"):
                mark = "？" if gap in ("？", "?") else "！"
                if _tonal_boundary(source, op[i - 1] + 1, op[i], mark):
                    removed_indexes.update(range(op[i - 1] + 1, op[i]))
                    insertions[op[i]] = mark
            elif not 2 <= offset < block.size - 1:
                continue
            elif not previous and len(gap) == 1 and gap in "，。；、：":
                insertions[op[i]] = gap
            elif not gap and previous in {"，", ",", "、"}:
                removed_indexes.update(range(op[i - 1] + 1, op[i]))
        if (reorder and block.size >= 2 and block.a + block.size == len(original)
                and block.b + block.size == len(edited)
                and not any(a <= op[-1] < b for a, b in locked_quotes)):
            gap = candidate[ep[-1] + 1:]
            if gap in ("？", "！", "?", "!"):
                mark = "？" if gap in ("？", "?") else "！"
                if _tonal_boundary(source, op[-1] + 1, len(source), mark):
                    removed_indexes.update(range(op[-1] + 1, len(source)))
                    suffix = mark
    for start, end in vetted_deletions:
        # An independently safe filler deletion should not be undone just
        # because the model also tried to reformat an unrelated number.
        left, right = op[start], op[end - 1] + 1
        if left == 0 or source[left - 1] in _LIGHT_PUNCT + " \t":
            # If the first entire sentence was a duplicated restart, its
            # separator goes with it; never output a dangling leading period.
            separators = "，,、 \t" + ("。." if left == 0 else "")
            while right < len(source) and source[right] in separators:
                right += 1
        removed_indexes.update(range(left, right))
    result = "".join(insertions.get(i, "") + ch for i, ch in enumerate(source) if i not in removed_indexes) + suffix
    return _intonation(source, result) if reorder else result


def _fluency_edits(source, candidate, repeats):
    """Reconcile local syntax, without authorizing deletion of arbitrary content words."""
    if any(ch in source for ch in '“”「」『』《》‘’"'):
        return source
    if repeats:
        source = _DEICTIC_RESTART.sub(lambda m: m[0] if re.search(
            r"逐字|原话|原文|重复的是|写的是", source[max(0, m.start() - 16):m.start()]
        ) else m["when"], source)
    # Compare complete clauses, not bags of words. Only the same governing
    # subject may reclaim its trailing adverb; never move it across a second event.
    pieces = _HARD_CLAUSE.split(source)
    proposed = _letters(candidate)[0]
    for i in range(0, len(pieces), 2):
        line = pieces[i]
        # Spoken 的/de can serve as adverb linker, or as a restart after
        # coordinated actions. No substitution of subject, predicate or fact.
        line = _ADVERB_ACTION.sub(r"\1地\2，", line)
        pieces[i] = line
        if not line or re.search(r"如果|但是|然后|或者|因为|而且|(?<!刚)才|只|也|不|没|未|别|并", line):
            continue
        moved = re.fullmatch(rf"({_PERSON})(把[^,，。！？；;]{{2,24}})[，,]\s*"
                             rf"([^,，。！？；;]{{1,16}}了)[,， ]*\1(已经|刚刚)", line)
        if moved and not re.search(r"我|你|他|她", moved[2][1:]) and not re.search(
                r"说|问|认为|以为|告诉", moved[2] + moved[3]):
            line = moved[1] + moved[4] + moved[2] + moved[3]
        if repeats:
            # Resumed topic: “这个问题我们需要解决一下这个问题”.
            topic = re.fullmatch(rf"({_TOPIC})[，, ]*({_PERSON}[^，,]{{1,24}})\1", line)
            if topic and _letters(topic[1] + topic[2])[0] in proposed:
                line = topic[1] + topic[2]
            # A repeated head in a cleft: “这份报告是我昨天写的这份报告”.
            cleft = re.fullmatch(rf"({_TOPIC})(是{_PERSON}[^，,]{{1,16}}的)\1", line)
            if cleft:
                line = cleft[1] + cleft[2]
            aside = re.fullmatch(rf"([^，,]*?({_PERSON}(?:觉得|认为|感觉))[^，,]+)[，,]\s*\2", line)
            if aside and _letters(aside[1])[0] in proposed:
                line = aside[1]
        pieces[i] = line
    result = "".join(pieces)
    # The full remaining lexical sequence must agree, so a time contraction
    # cannot conceal a changed event, person, or figure elsewhere.
    if "的时候" in result and _letters(result.replace("的时候", "时"))[0] == proposed:
        result = result.replace("的时候", "时")
    return result


def uses_local_text(config, action):
    return action in ("translate", "refine") and config.get(
        "text_processing_engine", "online") == "local"


def uses_local_command(config):
    mode = config.get("command_processing_engine", "inherit")
    return (mode == "local" or
            (mode == "inherit" and config.get("text_processing_engine", "online") == "local"))


_QUESTION_END = re.compile(
    r"(?:对不对|是不是|好不好|行不行|能不能|可不可以|有没有|要不要|会不会|吗)$")
_QUESTION_START = re.compile(
    r"^(?:你们|我们|你|您|他|她|这|那)?(?:是不是|能不能|可不可以|有没有|要不要|会不会)")
_QUESTION_PHRASES = {
    "你说对不对": "Do you think that's right?",
    "你说这样对不对": "Do you think this is right?",
    "你觉得对不对": "Do you think that's right?",
    "对不对": "Is that right?",
}


def _question_source(text, target):
    source = text.strip()
    if source.endswith(("?", "？")):
        return True
    return target == "en" and bool(
        _QUESTION_END.search(source.rstrip("。.!！ ")) or _QUESTION_START.search(source))


def _question_result(text):
    return (text.endswith(("?", "？"))
            and not re.fullmatch(r"[\s\W]*(?:yes|no|对|不对|不是|是|不)[\s\W]*",
                                 text, flags=re.IGNORECASE))


def asset_root() -> Path | None:
    if sys.platform != "win32":
        return None
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "local_text"
    configured = os.environ.get("VOXAI_LOCAL_TEXT_ASSETS")
    return Path(configured).resolve() if configured else None


def asset_files(root: Path) -> tuple[Path, Path]:
    return root / "runtime" / "llama-server.exe", root / MODEL_FILE


def asset_is_ready(root: Path | None) -> bool:
    return root is not None and all(p.is_file() for p in asset_files(root))


def media_dialogue_worker(root, directory):
    """Admit a separately validated adapter; never load it for F6 or translation."""
    if not asset_is_ready(root):
        return None
    try:
        directory = Path(directory)
        manifest = directory / "manifest.json"
        if directory.is_symlink() or manifest.is_symlink() or manifest.stat().st_size > 4096:
            return None
        gate = json.loads(manifest.read_text("utf-8"))
        sha = gate.get("sha256")
        if (gate.get("scope") != "media-dialogue" or gate.get("release_gate") != "passed"
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
                or gate.get("unsafe") != 0 or gate.get("legacy_pass") is not True):
            return None
        adapter = directory / "media-dialogue-f16.gguf"
        if adapter.is_symlink() or not 1_000_000 <= adapter.stat().st_size <= 20_000_000:
            return None
        return LocalTextWorker(root, adapter=adapter, adapter_sha256=sha)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def split_text(text: str) -> list[str]:
    """Keep all source text and cut on punctuation when possible."""
    pieces = []
    start = 0
    while start < len(text):
        end = min(start + MAX_CHARS, len(text))
        if end < len(text):
            cut = max(text.rfind(mark, start + MAX_CHARS // 2, end)
                      for mark in ("\n", "。", "！", "？", ";", "；", ". ", "! ", "? "))
            if cut >= start:
                end = cut + 1
        pieces.append(text[start:end])
        start = end
    return pieces


def _clean_output(text: str) -> str:
    value = str(text or "").strip()
    return re.sub(r"^<think>\s*</think>\s*", "", value, flags=re.IGNORECASE)


class LocalTextWorker:
    """Own one authenticated loopback process. Idle work is never remote."""

    def __init__(self, root, *, adapter=None, adapter_sha256=""):
        self.root = root
        self._lock = threading.RLock()
        self._job = threading.Lock()
        self._process = None
        self._client = None
        self._base = ""
        self._timer = None
        self._closed = False
        self._refine_prefix = ""
        self._adapter = Path(adapter).resolve(strict=True) if adapter is not None else None
        self._adapter_sha256 = adapter_sha256

    def _stop_locked(self):
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
        proc, self._process = self._process, None
        client, self._client = self._client, None
        self._refine_prefix = ""
        if proc is not None and proc.poll() is None:
            proc.terminate()
        if client is not None:
            client.close()

    def close(self):
        with self._lock:
            self._closed = True
            self._stop_locked()

    def _idle(self):
        # Timer may have fired just as the next background job arrived.
        if self._job.acquire(blocking=False):
            try:
                with self._lock:
                    if self._timer is threading.current_thread():
                        self._stop_locked()
            finally:
                self._job.release()

    def prewarm(self, prefix=None):
        """Optionally prefill the exact local F6 prompt; never send user speech."""
        if self._closed or not asset_is_ready(self.root) or not self._job.acquire(blocking=False):
            return
        try:
            client, base = self._start(None)
            if prefix and self._adapter is None:
                stamp = hashlib.sha256(prefix.encode("utf-8")).hexdigest()
                if stamp != self._refine_prefix:
                    self._send(client, base, [{"role": "system", "content": prefix},
                               {"role": "user", "content": TextRefiner.compile_user_text("。") }],
                               max_tokens=1, cache_prompt=True, prefill=True)
                    self._refine_prefix = stamp
            with self._lock:
                if not self._closed:
                    self._timer = threading.Timer(IDLE_SECONDS, self._idle)
                    self._timer.daemon = True
                    self._timer.start()
        except (OSError, RuntimeError, AbortedByUser, ValueError, KeyError, requests.RequestException):
            with self._lock:
                self._stop_locked()
        finally:
            self._job.release()

    def _start(self, cancel_check):
        with self._lock:
            if self._closed:
                raise AbortedByUser()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._process is not None and self._process.poll() is None:
                return self._client, self._base
            if not asset_is_ready(self.root):
                raise RuntimeError("未安装本地文本模型或运行组件")
            exe, model = asset_files(self.root)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            secret = secrets.token_urlsafe(32)
            environment = {k: v for k, v in os.environ.items()
                           if not k.upper().startswith(("LLAMA_", "GGML_"))}
            threads = max(2, min(4, (os.cpu_count() or 4) // 2))
            args = [str(exe), "--model", str(model), "--alias", MODEL_ALIAS,
                    "--host", "127.0.0.1", "--port", str(port), "--api-key", secret,
                    "--offline", "--no-webui", "--no-webui-mcp-proxy", "--no-slots",
                    "--no-cache-prompt" if self._adapter is not None else "--cache-prompt",
                    "--cache-ram", str(0 if self._adapter is not None else REFINE_CACHE_MIB),
                    "--log-disable", "--ctx-size", str(CONTEXT_TOKENS),
                    "--parallel", "1", "--threads", str(threads), "--threads-batch", str(threads),
                    "--n-gpu-layers", "0", "--chat-template-kwargs", '{"enable_thinking":false}']
            if self._adapter is not None:
                with self._adapter.open("rb") as stream:
                    magic = stream.read(4)
                    stream.seek(0)
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                if magic != b"GGUF" or not secrets.compare_digest(actual, self._adapter_sha256):
                    raise RuntimeError("本地管家适配器校验未通过")
                args += ["--lora", str(self._adapter)]
            self._process = proc = subprocess.Popen(
                args, cwd=str(exe.parent), env=environment, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)))
            self._client = client = requests.Session()
            client.trust_env = False
            client.headers["Authorization"] = "Bearer " + secret
            self._base = base = f"http://127.0.0.1:{port}"

        deadline = time.monotonic() + 20
        while proc.poll() is None and time.monotonic() < deadline:
            if self._closed or (cancel_check and cancel_check()):
                raise AbortedByUser()
            try:
                # /v1/models requires this process's key; do not accept a
                # different service merely because a port responds to /health.
                with client.get(base + "/v1/models", timeout=(.25, .5),
                                allow_redirects=False) as reply:
                    if reply.status_code == 200 and any(
                            item.get("id") == MODEL_ALIAS for item in reply.json().get("data", [])):
                        return client, base
            except (requests.RequestException, ValueError, AttributeError):
                pass
            time.sleep(.08)
        raise RuntimeError("本地文本模型未能启动")

    def _send(self, client, base, messages, *, max_tokens, cache_prompt, prefill=False, base_only=False):
        with client.post(
                base + "/v1/chat/completions", allow_redirects=False,
                json={"model": MODEL_ALIAS, "messages": messages, "temperature": 0,
                      "max_tokens": max_tokens, "stream": False,
                      **({"lora":[{"id":0,"scale":0.0}]} if base_only and self._adapter is not None else {}),
                      "cache_prompt": bool(cache_prompt and self._adapter is None)}, timeout=(1, 45)) as reply:
            if reply.status_code != 200:
                raise RuntimeError(f"本地文本模型返回错误 ({reply.status_code})")
            choice = reply.json()["choices"][0]
            if prefill:
                return ""  # A capped one-token prime is deliberately incomplete.
            if choice.get("finish_reason") == "length":
                raise RuntimeError("本地文本模型输出不完整")
            return _clean_output(choice["message"].get("content"))

    def fits_whole_refine(self, system, body, cancel_check=None):
        """Exact local tokenizer/template probe, only for would-be multi-part F6; no inference."""
        while not self._job.acquire(timeout=.07):
            if self._closed or (cancel_check and cancel_check()):
                raise AbortedByUser()
        try:
            client, base = self._start(cancel_check)
            messages = [{"role":"system", "content":system}, {"role":"user", "content":body}]
            with client.post(base + "/apply-template", json={"messages":messages},
                             timeout=(.5, 2), allow_redirects=False) as response:
                response.raise_for_status()
                rendered = response.json()["prompt"]
            with client.post(base + "/tokenize", json={"content":rendered, "parse_special":True},
                             timeout=(.5, 2), allow_redirects=False) as response:
                response.raise_for_status()
                token_count = len(response.json()["tokens"])
            return 0 < token_count <= CONTEXT_TOKENS - OUTPUT_TOKENS - 16
        except (ValueError, OSError, KeyError, requests.RequestException):
            return False
        finally:
            self._job.release()

    def complete(self, messages, cancel_check=None, *, max_tokens=OUTPUT_TOKENS, cache_prompt=False, base_only=False):
        while not self._job.acquire(timeout=.07):
            if self._closed or (cancel_check and cancel_check()):
                raise AbortedByUser()
        try:
            if cancel_check and cancel_check():
                raise AbortedByUser()
            client, base = self._start(cancel_check)

            def request():
                return self._send(client, base, messages, max_tokens=max_tokens, cache_prompt=cache_prompt,
                                  **({"base_only":True} if base_only else {}))

            result = call_with_cancel(request, cancel_check, interval=.06)
            with self._lock:
                if self._closed:
                    raise AbortedByUser()
                prefix = next((item["content"] for item in messages if item.get("role") == "system"), "")
                self._refine_prefix = (hashlib.sha256(prefix.encode("utf-8")).hexdigest()
                                       if cache_prompt and prefix and self._adapter is None else "")
                self._timer = threading.Timer(IDLE_SECONDS, self._idle)
                self._timer.daemon = True
                self._timer.start()
            return result
        except Exception:
            with self._lock:
                self._stop_locked()
            raise
        finally:
            self._job.release()


class LocalTextRefiner:
    """Local text-only assistance; no tool access or provider fallback."""

    def __init__(self, worker, target_lang="en", status_callback=None, *, refine_prompt_getter=None,
                 translate_prompt_getter=None, ask_prompt_getter=None):
        self.worker = worker
        self.target_lang = target_lang
        self.status_callback = status_callback or (lambda message: None)
        self.refine_prompt_getter = refine_prompt_getter or (lambda: "")
        self.translate_prompt_getter = translate_prompt_getter or (lambda: "")
        self.ask_prompt_getter = ask_prompt_getter or (lambda: "")
        self._last_refine_plan = None

    @staticmethod
    def _editable(getter):
        value = getter()
        return value.strip() if isinstance(value, str) else ""

    def translate(self, text, target=None, profession_prompt="", stream_callback=None,
                  cancel_check=None):
        code = str(target or self.target_lang or "en").lower()
        language = LANGUAGES.get(code, "")
        if not language:
            self.status_callback("本地模式目前只支持中英互译；其他语言可手动切换在线模型")
            return None
        target_name = LANG_NAMES.get(code, language)
        custom = self._editable(self.translate_prompt_getter)
        display = (custom or TextRefiner.DEFAULT_TRANSLATE_PROMPT).replace("{lang}", target_name)
        system = TextRefiner.compile_transmission_prompt("translate", display, profession_prompt, target_name)
        system = (f"翻译任务：把 <voice_transcript> 内的全部原文翻译成{target_name}，只输出{target_name}译文。\n"
                  + system +
                  f"\n再次确认，目标语言是{target_name}。按场景提示词中的术语表和指定译名翻译，"
                  "不自行替换指定译名；其余内容保持原意。保留人名、数值、时间、否定和疑问；只翻译，不回答。")
        return self._process(text, system, cancel_check, translation=True, target=code,
                             use_fixed_question=not (custom or profession_prompt.strip()))

    def _refine_system(self, scene, profession_prompt):
        return self._refine_plan(profession_prompt)[0]

    def _refine_plan(self, profession_prompt):
        display = self._editable(self.refine_prompt_getter) or TextRefiner.DEFAULT_REFINE_PROMPT
        key = (display, profession_prompt)
        cached = self._last_refine_plan
        if cached is not None and cached[0] == key:
            return cached[1]
        plan = (TextRefiner.compile_transmission_prompt("refine", display, profession_prompt),
                _cleanup_requested(display, profession_prompt), _term_choices(display, profession_prompt),
                bool(_REORDER.search(display + "\n" + profession_prompt)
                     and not _VERBATIM.search(display + "\n" + profession_prompt)), _scoped_required_terms(profession_prompt))
        self._last_refine_plan = (key, plan)
        return plan

    def prewarm_refine(self, scene, profession_prompt):
        self.worker.prewarm(self._refine_system(scene, profession_prompt))

    def refine(self, text, scene="", profession_prompt="", stream_callback=None,
               cancel_check=None):
        system, cleanup, choices, reorder, required_terms = self._refine_plan(profession_prompt)
        source = str(text or "").strip()
        deadline = time.monotonic() + FIRST_REFINE_BUDGET if len(source) <= 180 else None

        def cancelled_or_late():
            return (cancel_check and cancel_check()) or (deadline is not None and time.monotonic() >= deadline)

        text = self._process(source, system, cancelled_or_late if deadline is not None else cancel_check,
                             cleanup=cleanup, choices=choices, reorder=reorder, required_terms=required_terms)
        if deadline is not None and not text and time.monotonic() >= deadline and not (cancel_check and cancel_check()):
            self.status_callback("本地整理超过等待时间，保留完整转写")
        if text and stream_callback and not (cancel_check and cancel_check()):
            stream_callback(text)  # Publish the complete, validated result; never a partial edit.
        return text

    def _command_reply(self, system, text, cancel_check, max_tokens):
        try:
            if cancel_check and cancel_check():
                return None
            value = self.worker.complete(
                [{"role": "system", "content": system}, {"role": "user", "content": text}],
                cancel_check, max_tokens=max_tokens)
            if cancel_check and cancel_check():
                return None
            return value if value and "<think>" not in value else None
        except AbortedByUser:
            return None
        except Exception:
            self.status_callback("本地指令模型未能返回结果，未使用在线模型")
            return None

    @staticmethod
    def compile_answer_prompt(display, profession_prompt):
        shared = TextRefiner.compile_transmission_prompt("ask", display or TextRefiner.DEFAULT_ASK_PROMPT,
                                                        profession_prompt)
        boundary = (
            "本地模型没有操作电脑、查阅文件和联网工具的权限。此处的‘执行’仅指生成文字。"
            "需要真实执行或实时数据但没有提供时，明确说不能执行或无法核实。"
            "不得声称已经打开、修改、发送或删除任何内容，不输出工具调用。")
        return boundary + "\n" + shared + "\n" + boundary

    def answer(self, text, cancel_check=None, *, profession_prompt="", content_contract=""):
        text = str(text or "").strip()
        if not text:
            return None
        if len(text) > MAX_CHARS:
            return "本地指令只处理简短文字，请缩短这次指令。"
        system = self.compile_answer_prompt(self._editable(self.ask_prompt_getter), profession_prompt)
        if content_contract:
            system += "\n" + content_contract
        return self._command_reply(system, text, cancel_check, 384 if content_contract else 192)

    def rank_app(self, system, candidates_json, cancel_check=None):
        return self._command_reply(system, candidates_json, cancel_check, 80)

    def plan_file_search(self, system, description_json, cancel_check=None):
        return self._command_reply(system, description_json, cancel_check, 192)

    def _process(self, text, system, cancel_check, *, translation=False, target="", use_fixed_question=False,
                 cleanup=(False, False), choices=(), reorder=False, required_terms=((), ())):
        text = str(text or "").strip()
        if not text:
            return None
        try:
            # No probes on the short interactive path. Retain existing chunking for
            # very long recordings, translations and prompt-specific augmented bodies.
            fits = getattr(self.worker, "fits_whole_refine", None)
            whole = (not translation and MAX_CHARS < len(text) <= 1000 and callable(fits)
                     and not any(bad in text for bad, _ in choices)
                     and fits(system, TextRefiner.compile_user_text(text), cancel_check) is True)
            pieces = [text] if whole else split_text(text)
            parts = []
            for part in pieces:
                if cancel_check and cancel_check():
                    raise AbortedByUser()
                if not part.strip():
                    parts.append(part)
                    continue
                question = translation and _question_source(part, target)
                phrase = (_QUESTION_PHRASES.get(re.sub(r"[\s，,。.!！?？]+", "", part))
                          if target == "en" and question and use_fixed_question else None)
                active_choices = choices
                cues, required = required_terms
                if not translation and required and not any(cue in part for cue in cues):
                    active_choices = ()   # Do not hint engineering collisions in an unrelated utterance.
                if phrase:
                    value = phrase
                else:
                    prompt = system
                    if question:
                        prompt += (
                            "\nQUESTION CHECK: Translate the question, not its answer. End with a question mark. "
                            + ("Example: 你说对不对？ → Do you think that's right?" if target == "en" else
                               "Example: Where are you going? → 你准备去哪儿？"))
                    body = TextRefiner.compile_user_text(part)
                    if not translation and active_choices:
                        hits = [(bad, good) for bad, good in active_choices if bad in part][:4]
                        if hits:
                            # Retrieve just the matching examples from this
                            # user's selected prompt, not a built-in word list.
                            hints = "；".join(f"{bad} → {good}" for bad, good in hits)
                            body += ("\n<scene_term_examples>" + html.escape(hints)
                                     + "</scene_term_examples>\n在当前专业语境适用时，按这些已选提示词示例采用规范词；"
                                       "不要添加原文没说的内容。")
                    value = self.worker.complete([{"role": "system", "content": prompt},
                                                  {"role": "user", "content": body}], cancel_check,
                                                 cache_prompt=not translation)
                if not value or "<think>" in value or len(value) > len(part) * 5 + 50:
                    raise RuntimeError("本地文本模型输出无效")
                if re.search(r"</?(?:voice_transcript|display_function_prompt|display_scene_context)>", value, re.I):
                    raise RuntimeError("本地模型未返回纯文本，已保留原文")
                if question and not _question_result(value):
                    raise RuntimeError("本地模型没有保留问句，未输入译文")
                if (translation and target == "en" and re.search(r"[\u3400-\u9fff]", part)
                        and not re.search(r"[A-Za-z]{2,}", re.sub(
                            r"\b[A-Za-z0-9_-]+\b", lambda m: "" if m.group() in part else m.group(),
                            value))):
                    raise RuntimeError("未得到英文译文")
                if translation and target == "en":
                    for source, translated in (
                        ("下周", "next"), ("本周", "this"),
                        ("提醒我", "remind me")):
                        if source in part and translated not in value.casefold():
                            raise RuntimeError("译文可能漏掉日期或提醒信息")
                    if re.search(r"不要|不能|不得|别(?=关|动|开|改|发|把)", part) and not re.search(
                            r"\b(?:no|not|never|cannot)\b|n['’]t\b", value, flags=re.IGNORECASE):
                        raise RuntimeError("译文可能漏掉否定词")
                if (translation and target == "zh"
                        and re.search(r"\b(?:do not|don't|must not|never)\b", part, flags=re.IGNORECASE)
                        and not re.search(r"不|别|勿|禁止", value)):
                    raise RuntimeError("译文可能漏掉否定词")
                if (translation and target == "zh" and re.search(r"[A-Za-z]{2,}", part)
                        and not re.search(r"[\u3400-\u9fff]", value)):
                    raise RuntimeError("未得到中文译文")
                old_numbers, new_numbers = _NUMBERS.findall(part), _NUMBERS.findall(value)
                if translation and old_numbers and old_numbers != new_numbers:
                    raise RuntimeError("本地处理结果改变了数字或时间")
                if translation:
                    parts.append(value)
                else:
                    if required:
                        part = _apply_required_terms(part, cues, required)
                        value = _apply_required_terms(value, cues, required)
                    parts.append(_guard_refine(part, value, cleanup, active_choices, reorder))
                if cancel_check and cancel_check():
                    raise AbortedByUser()
            return "\n".join(parts)
        except AbortedByUser:
            return None
        except RuntimeError as exc:
            self.status_callback(str(exc))
            return None
        except Exception:
            self.status_callback("本地文本模型处理失败，未调用在线接口")
            return None
