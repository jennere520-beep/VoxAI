"""界面语言包：zh_CN / en_US

动态状态消息（识别进度、错误详情）保持中文；本模块覆盖静态 UI 文案。
"""
import re
from typing import Dict

_LANG = "zh_CN"

STRINGS: Dict[str, Dict[str, str]] = {
    # ─── 主窗口 ───
    "app.title": {"zh_CN": "VoxAI", "en_US": "VoxAI"},
    "status.ready": {"zh_CN": "就绪", "en_US": "Ready"},
    "btn.record_start": {"zh_CN": "🎤 开始录音", "en_US": "🎤 Start Recording"},
    "btn.record_stop": {"zh_CN": "⏹ 停止录音", "en_US": "⏹ Stop Recording"},
    "btn.settings": {"zh_CN": "⚙ 设置", "en_US": "⚙ Settings"},
    "btn.memory": {"zh_CN": "📝 记忆", "en_US": "📝 Memory"},
    "btn.help": {"zh_CN": "❓ 帮助", "en_US": "❓ Help"},
    "btn.copy": {"zh_CN": "复制", "en_US": "Copy"},
    "btn.clear": {"zh_CN": "清空", "en_US": "Clear"},
    "btn.manual_input": {"zh_CN": "手动输入", "en_US": "Input"},
    "btn.remember": {"zh_CN": "记住修正", "en_US": "Memorize"},
    "btn.floating": {"zh_CN": "悬浮窗", "en_US": "Float"},
    "btn.history": {"zh_CN": "历史", "en_US": "History"},
    "btn.conversation": {"zh_CN": "AI 对话", "en_US": "AI Chat"},
    "btn.test_connection": {"zh_CN": "测试连接", "en_US": "Test"},
    "msg.testing": {"zh_CN": "测试中...", "en_US": "Testing..."},
    "history.title": {"zh_CN": "最近识别结果", "en_US": "Recent Results"},
    "history.empty": {"zh_CN": "暂无历史记录", "en_US": "No history yet"},
    "history.restore": {"zh_CN": "取回", "en_US": "Restore"},
    "label.profession": {"zh_CN": "模式:", "en_US": "Mode:"},
    "label.engine": {"zh_CN": "引擎:", "en_US": "Engine:"},
    "label.mic": {"zh_CN": "麦克风:", "en_US": "Microphone:"},
    "label.translate_target": {"zh_CN": "翻译目标:", "en_US": "Translate to:"},
    "label.result": {"zh_CN": "识别结果", "en_US": "Result"},
    "check.auto_input": {"zh_CN": "识别后自动输入", "en_US": "Auto input after recognition"},
    "check.edit_first": {"zh_CN": "输入前需确认", "en_US": "Confirm before input"},
    "dialog.remember.title": {"zh_CN": "记住修正", "en_US": "Memorize Correction"},
    "dialog.remember.original": {"zh_CN": "原内容:", "en_US": "Original:"},
    "dialog.remember.corrected": {"zh_CN": "修正为:", "en_US": "Correct to:"},
    "dialog.remember.save": {"zh_CN": "保存", "en_US": "Save"},
    "dialog.remember.cancel": {"zh_CN": "取消", "en_US": "Cancel"},
    "msg.no_result": {"zh_CN": "当前没有识别结果，无法记忆修正", "en_US": "No result to memorize"},
    "msg.copied": {"zh_CN": "已复制到剪贴板", "en_US": "Copied to clipboard"},
    "check.sound_feedback": {"zh_CN": "提示音反馈", "en_US": "Sound feedback"},
    "check.copy_clipboard": {"zh_CN": "识别后复制到剪贴板", "en_US": "Copy result to clipboard"},
    "check.wechat_safe_input": {"zh_CN": "微信长文本可靠输入（临时使用并恢复剪贴板）", "en_US": "Reliable long-text input for WeChat (temporary clipboard transaction)"},
    "hint.wechat_safe_input": {"zh_CN": "整段一次粘贴后恢复原剪贴板；若期间复制了新内容则保留新内容。全程不使用 OLE。", "en_US": "Pastes once, restores the prior clipboard, and keeps any newer user copy. OLE is never used."},
    "settings.ask_llm_enable": {"zh_CN": "智能管家（F7）使用独立 AI 接口（不与其他功能共用）", "en_US": "Smart assistant (F7) uses a dedicated AI provider (not shared)"},
    "settings.ask_provider": {"zh_CN": "指令供应商:", "en_US": "Ask Provider:"},

    # ─── 设置弹窗 ───
    "settings.title": {"zh_CN": "设置", "en_US": "Settings"},
    "settings.general": {"zh_CN": "通用", "en_US": "General"},
    "settings.recognition": {"zh_CN": "语音识别", "en_US": "Speech Recognition"},
    "settings.input": {"zh_CN": "输入", "en_US": "Input"},
    "settings.lang": {"zh_CN": "界面语言:", "en_US": "Language:"},
    "settings.record_hotkey": {"zh_CN": "录音热键:", "en_US": "Record hotkey:"},
    "settings.translate_hotkey": {"zh_CN": "翻译热键:", "en_US": "Translate hotkey:"},
    "settings.refine_hotkey": {"zh_CN": "整理热键:", "en_US": "Refine hotkey:"},
    "settings.ask_hotkey": {"zh_CN": "智能管家热键:", "en_US": "Smart assistant hotkey:"},
    "settings.whisper_model": {"zh_CN": "Whisper 模型:", "en_US": "Whisper model:"},
    "settings.llm": {"zh_CN": "智能整理 / 翻译 / 指令（在线 LLM）", "en_US": "Refine / Translate / Ask (online LLM)"},
    "settings.professions": {"zh_CN": "模式管理", "en_US": "Modes"},
    "settings.ear_style": {"zh_CN": "悬浮球耳朵:", "en_US": "Pet ears:"},
    "settings.pet_model": {"zh_CN": "悬浮球模型:", "en_US": "Pet model:"},
    "menu.pet_model": {"zh_CN": "宠物模型", "en_US": "Pet model"},
    "menu.pet_expr": {"zh_CN": "表情", "en_US": "Expression"},
    "ear.cat": {"zh_CN": "猫耳", "en_US": "Cat"},
    "ear.bear": {"zh_CN": "熊耳", "en_US": "Bear"},
    "ear.rabbit": {"zh_CN": "兔耳", "en_US": "Rabbit"},
    "settings.professions_hint": {"zh_CN": "列出的模式会显示在主界面下拉；名称可直接修改（留空恢复默认）；「添加模式」可找回内置或由 AI 生成自定义；通用模式提示词中的 {professions} 会在使用时自动替换为这里可见模式的名称", "en_US": "Listed modes appear in the main window dropdown; names editable (clear to reset); Add Mode restores built-ins or AI-generates custom ones; {professions} in the General-mode prompt auto-expands to these visible mode names at use"},
    "btn.recommend_prompt": {"zh_CN": "插入推荐提示词", "en_US": "Insert suggested prompt"},
    "btn.copy_prompt_template": {"zh_CN": "复制求提示词话术", "en_US": "Copy prompt request"},
    "btn.ai_optimize_prompt": {"zh_CN": "AI 优化提示词", "en_US": "AI Optimize Prompt"},
    "btn.get_apikey": {"zh_CN": "获取密钥 ↗", "en_US": "Get key ↗"},
    "settings.pain_hint": {"zh_CN": "写下使用中的烦恼，AI 将结合当前提示词定向优化（Ctrl+Enter 确认）：", "en_US": "Describe your pain point; AI will optimize the current prompt accordingly (Ctrl+Enter to confirm):"},
    "btn.confirm": {"zh_CN": "确定", "en_US": "OK"},
    "msg.enter_pain": {"zh_CN": "请先在输入框里写下使用中遇到的烦恼", "en_US": "Please enter your pain point first"},
    "msg.optimizing": {"zh_CN": "优化中…", "en_US": "Optimizing…"},
    "msg.optimize_failed": {"zh_CN": "AI 优化失败", "en_US": "AI optimize failed"},
    "settings.llm_enable": {"zh_CN": "启用在线功能（翻译/整理/指令手势与热键需要）", "en_US": "Enable online features (gestures & hotkeys)"},
    "settings.provider": {"zh_CN": "供应商:", "en_US": "Provider:"},
    "settings.model": {"zh_CN": "模型:", "en_US": "Model:"},
    "settings.prompt": {"zh_CN": "提示词:", "en_US": "Prompt:"},
    "btn.save": {"zh_CN": "保存", "en_US": "Save"},
    "btn.cancel": {"zh_CN": "取消", "en_US": "Cancel"},
    "btn.reset_default": {"zh_CN": "恢复默认", "en_US": "Reset"},
    "msg.restart_needed": {"zh_CN": "语言切换将在重启后生效", "en_US": "Language change takes effect after restart"},
    "btn.hotkey_probe": {"zh_CN": "检测", "en_US": "Check"},
    "probe.ok": {"zh_CN": "✓ 可用", "en_US": "✓ Free"},
    "probe.taken": {"zh_CN": "✗ 被占用", "en_US": "✗ In use"},
    "probe.invalid": {"zh_CN": "格式无效", "en_US": "Invalid"},
    "msg.hotkey_dup": {"zh_CN": "四个热键不能重复，请修改后再保存", "en_US": "Hotkeys must be unique. Please fix and save again."},
    "msg.no_recommended_prompt": {"zh_CN": "当前提示词类型没有推荐内容；可点击『复制求提示词话术』去大模型生成", "en_US": "No suggestion for this prompt type; use 'Copy prompt request' to generate one with an LLM"},

    # ─── 记忆管理 ───
    "memory.title": {"zh_CN": "记忆管理", "en_US": "Memory Manager"},
    "memory.hint": {"zh_CN": "当识别结果包含『原内容』时，会自动替换为『修正内容』", "en_US": "『Original』 will be auto-replaced with 『Correction』 in results"},
    "btn.delete": {"zh_CN": "删除选中", "en_US": "Delete"},
    "btn.clear_all": {"zh_CN": "清空全部", "en_US": "Clear All"},
    "btn.add": {"zh_CN": "添加记忆", "en_US": "Add"},
    "memory.confirm_clear": {"zh_CN": "确定要清空所有记忆吗？此操作不可恢复。", "en_US": "Clear all memories? This cannot be undone."},
    "memory.original": {"zh_CN": "原内容:", "en_US": "Original:"},
    "memory.corrected": {"zh_CN": "修正为:", "en_US": "Correction:"},
    "memory.empty_warn": {"zh_CN": "原内容和修正内容都不能为空", "en_US": "Both fields are required"},
    "memory.same_warn": {"zh_CN": "原内容和修正内容不能相同", "en_US": "Original and correction cannot be identical"},

    # ─── 悬浮窗菜单 ───
    "menu.main": {"zh_CN": "主界面", "en_US": "Main Window"},
    "menu.pause": {"zh_CN": "暂停/继续", "en_US": "Pause/Resume"},
    "menu.lock": {"zh_CN": "锁定位置", "en_US": "Lock Position"},
    "menu.unlock": {"zh_CN": "解锁位置", "en_US": "Unlock Position"},
    "menu.reset_pos": {"zh_CN": "重置位置", "en_US": "Reset Position"},
    "menu.conversation": {"zh_CN": "AI 对话与记忆", "en_US": "AI Chat & Memory"},
    "menu.hide": {"zh_CN": "隐藏悬浮窗", "en_US": "Hide"},

    # ─── 托盘菜单 ───
    "tray.show": {"zh_CN": "显示主窗口", "en_US": "Show Window"},
    "tray.toggle": {"zh_CN": "开始/停止录音", "en_US": "Start/Stop Recording"},
    "tray.settings": {"zh_CN": "设置", "en_US": "Settings"},
    "tray.admin_restart": {"zh_CN": "以管理员身份重启", "en_US": "Restart as Admin"},
    "tray.exit": {"zh_CN": "退出", "en_US": "Exit"},
}


def set_lang(lang: str) -> None:
    global _LANG
    if lang in ("zh_CN", "en_US"):
        _LANG = lang


def get_lang() -> str:
    return _LANG


def bilingual(zh: str, en: str) -> str:
    """Choose a user-facing string from the current Settings language."""
    return en if _LANG == "en_US" else zh


_RUNTIME_EXACT_EN = {
    "就绪": "Ready",
    "全局热键已注册": "Global hotkeys registered",
    "正在取消当前任务...": "Cancelling the current task...",
    "录音启动失败": "Failed to start recording",
    "已连续 1 分钟无声音，自动停止录音": "No voice detected for one minute; recording stopped automatically",
    "已取消本次识别": "Recognition cancelled",
    "录音结束，正在处理...": "Recording finished; processing...",
    "没有录到音频": "No audio was recorded",
    "已取消，本次不输出": "Cancelled; no output will be produced",
    "未检测到语音，本次不识别": "No speech detected; recognition skipped",
    "识别器未初始化": "Recognizer is not initialized",
    "模型加载超时，请检查网络或模型配置": "Model loading timed out; check the network or model settings",
    "未能识别到有效语音": "No valid speech was recognized",
    "处理失败，请重试": "Processing failed; please retry",
    "正在智能整理文本...": "Refining text...",
    "整理失败，已按原文输出": "Refining failed; original text was used",
    "正在翻译...": "Translating...",
    "翻译失败，已按原文输出": "Translation failed; original text was used",
    "正在理解指令...": "Understanding the command...",
    "指令失败，已按原文输出": "Command processing failed; original text was used",
    "正在读取 Open-Meteo 实时天气...": "Reading live weather from Open-Meteo...",
    "识别完成": "Recognition complete",
    "正在使用一体化转写...": "Using unified transcription...",
    "一体化识别失败，请重试": "Unified recognition failed; please retry",
    "处理失败，已按原文输出": "Processing failed; original text was used",
    "一体化处理失败，请重试": "Unified processing failed; please retry",
    "上一次文字仍在输入，请稍候": "Previous text is still being entered; please wait",
    "正在输入到目标窗口…": "Entering text into the target window...",
    "输入失败，请手动复制粘贴": "Input failed; please copy and paste manually",
    "输入任务启动失败": "Failed to start the input task",
    "本次结果没有可编辑的识别源文本": "This result has no editable recognized source",
    "正在修改本次输入（不写入纠错记忆）...": "Updating this input without saving a correction rule...",
    "设置已保存": "Settings saved",
    "没有可输入的内容": "There is no text to enter",
    "录音继续": "Recording resumed",
    "录音已暂停": "Recording paused",
    "录音已停止": "Recording stopped",
    "录音继续中...": "Recording resumed...",
    "没有录到音频数据": "No audio data was recorded",
    "正在识别...": "Recognizing...",
    "百度 API 密钥未配置": "Baidu API credentials are not configured",
    "百度 API 已连接": "Baidu API connected",
    "在线整理未配置，请在设置中填写 API 信息": "Online refining is not configured; enter the API settings",
    "网络波动，正在自动重试...": "Network unstable; retrying automatically...",
    "说话太短或音量过低，请说满 1 秒以上再试": "Speech was too short or quiet; speak for at least one second",
}


_RUNTIME_PATTERNS_EN = (
    (r"^场景已切换为[:：]\s*(.+)$", r"Mode changed to: \1"),
    (r"^麦克风已切换为[:：]\s*(.+)$", r"Microphone changed to: \1"),
    (r"^翻译目标已切换为[:：]\s*(.+)$", r"Translation target changed to: \1"),
    (r"^正在录音，请说话(.*)\.\.\.$", r"Recording; please speak\1..."),
    (r"^正在等待 (.+) 模型加载\.\.\.$", r"Waiting for the \1 model to load..."),
    (r"^识别异常[:：]\s*(.*)$", r"Recognition error: \1"),
    (r"^识别完成，请确认后点击.+$", r"Recognition complete; review it and click Manual Input"),
    (r"^已输入到目标窗口(.*)$", r"Text entered into the target window\1"),
    (r"^已按记忆修正 (\d+) 处$", r"Corrected \1 item(s) from memory"),
    (r"^正在加载 (.+) 模型\.\.\.$", r"Loading \1 model..."),
    (r"^(.+) 模型加载完成(.*)$", r"\1 model loaded\2"),
    (r"^(.+) 加载失败[:：]\s*(.*)$", r"Failed to load \1: \2"),
    (r"^识别失败[:：]\s*(.*)$", r"Recognition failed: \1"),
    (r"^正在使用(.+)识别\.\.\.$", r"Recognizing with \1..."),
    (r"^(.+) API Key 未配置，请在设置中填写$", r"\1 API Key is not configured; enter it in Settings"),
    (r"^(.+) 识别已就绪$", r"\1 recognition is ready"),
    (r"^(.+) 已就绪$", r"\1 is ready"),
    (r"^(.+)识别失败[:：]\s*(.*)$", r"\1 recognition failed: \2"),
    (r"^(.+) 下载完成，正在加载本地模型…$", r"\1 downloaded; loading the local model..."),
    (r"^热键冲突[:：](.+)$", r"Hotkey conflict: \1"),
    (r"^设置语言切换将在重启后生效$", r"Language change takes effect after restart"),
)


def _runtime_fallback_en(value: str) -> str:
    """Return an English-only category message for untranslated details."""
    if any(word in value for word in ("失败", "错误", "异常", "超时", "冲突")):
        return "Operation failed. Check the main window or logs for details."
    if any(word in value for word in ("正在", "等待", "加载", "下载", "处理中")):
        return "Processing..."
    if "录音" in value:
        return "Recording status updated"
    if "识别" in value:
        return "Recognition status updated"
    if any(word in value for word in ("输入", "修正", "修改", "学习")):
        return "Text correction status updated"
    return "Status updated"


def localize_runtime(text: str) -> str:
    """Localize dynamic status/bubble messages without touching recognized text."""
    value = str(text or "")
    if _LANG != "en_US":
        return value
    exact = _RUNTIME_EXACT_EN.get(value)
    if exact:
        return exact
    for pattern, replacement in _RUNTIME_PATTERNS_EN:
        if re.search(pattern, value):
            translated = re.sub(pattern, replacement, value)
            return (translated if not re.search(r"[㐀-鿿]", translated)
                    else _runtime_fallback_en(value))
    if not re.search(r"[㐀-鿿]", value):
        return value
    return _runtime_fallback_en(value)


def t(key: str) -> str:
    entry = STRINGS.get(key)
    if not entry:
        return key
    return entry.get(_LANG, entry.get("zh_CN", key))
