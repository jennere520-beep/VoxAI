"""语音识别接口模块
支持：
- faster-whisper 本地模型（默认）
- 在线识别（供应商可选，见 core/stt_presets.py）：
  OpenAI 兼容音频接口（硅基流动/OpenAI/Groq/自定义）、百度 REST API、
  阿里云百炼 DashScope 流式识别（paraformer-realtime-v2）

注意：SenseVoice 依赖 funasr/torch 未纳入依赖，工厂层会回退为 Whisper。
"""
import base64
import json
import logging
import os
import re
from http import HTTPStatus
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable, Optional, Tuple

import requests

# 国内直连 HuggingFace 经常失败，默认走镜像；用户可自行用环境变量覆盖
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from core.stt_presets import (active_stt_key, legacy_provider_of,
                              normalize_stt_providers, provider_by_key)
from core.abort_watch import AbortedByUser, call_with_cancel
from core.local_asr_preview import PreviewEngine, MODELS, model_key, preview_root
from core.network_transport import RoutedAPISession
from utils.paths import ensure_dir


# 常见语言代码映射：配置里的区域写法 → faster-whisper 的语言代码
_LANG_MAP = {
    "zh": "zh", "zh-cn": "zh", "zh-tw": "zh", "zh-hk": "zh",
    "en": "en", "en-us": "en", "en-gb": "en",
    "ja": "ja", "ja-jp": "ja",
    "ko": "ko", "ko-kr": "ko",
}


def normalize_language(code: str) -> Optional[str]:
    """把 'zh-CN' 之类的配置值转成 faster-whisper 语言代码；auto/未知 → None（自动检测）"""
    if not code or code.lower() == "auto":
        return None
    return _LANG_MAP.get(code.lower()) or code.split("-")[0].lower() or None


class RecognitionResult:
    """识别结果包装"""

    def __init__(self, text: str, confidence: float = 0.0, raw: Optional[dict] = None):
        self.text = text or ""
        self.confidence = confidence
        self.raw = raw or {}


class BaseRecognizer(ABC):
    """识别器抽象基类"""

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None):
        self.status_callback = status_callback or (lambda msg: None)
        self._ready = False

    @abstractmethod
    def name(self) -> str:
        pass

    @abstractmethod
    def load(self) -> bool:
        """加载模型/资源，返回是否成功"""
        pass

    @abstractmethod
    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        """识别音频文件，返回结果"""
        pass

    def close(self) -> None:
        """释放模型/资源。切换引擎时调用，默认空实现。"""
        self._ready = False

    @property
    def is_ready(self) -> bool:
        return self._ready


class PreviewLocalRecognizer(BaseRecognizer):
    """Keep recording, input injection and post-processing on the existing path."""

    def __init__(self, root, key, config, status_callback=None):
        super().__init__(status_callback)
        self.key = key
        language = normalize_language(config.get("input_lang", "auto")) or ""
        self.engine = PreviewEngine(root, key, language, threads=4)
        self.vad_filter = config.get("vad_filter", True)
        self._load_lock = threading.Lock()
        self._closed = False

    def name(self):
        return MODELS[self.key][0]

    def load(self):
        with self._load_lock:
            if self._closed:
                return False
            if self._ready:
                return True
            try:
                self.status_callback(f"正在加载 {self.name()}…")
                self.engine.load()
            except Exception as exc:
                if not self._closed:
                    self.status_callback(f"本地模型加载失败：{exc}")
                return False
            if self._closed:
                return False
            self._ready = True
            self.status_callback(f"{self.name()} 已就绪，可以录音")
            return True

    def recognize(self, audio_path, cancel_check=None):
        if cancel_check and cancel_check():
            return RecognitionResult("")
        if not self._ready and not self.load():
            return RecognitionResult("")
        try:
            from faster_whisper.audio import decode_audio
            from faster_whisper.vad import VadOptions, get_speech_timestamps
            samples = decode_audio(str(audio_path), sampling_rate=16000)
            if samples.size == 0 or (self.vad_filter and not get_speech_timestamps(
                    samples, VadOptions(min_silence_duration_ms=500, threshold=0.3,
                                        min_speech_duration_ms=100, speech_pad_ms=400))):
                return RecognitionResult("")
            value = self.engine.transcribe(samples, cancel_check)
            return RecognitionResult(value, 0.8 if value else 0.0)
        except AbortedByUser:
            return RecognitionResult("")
        except Exception as exc:
            self.status_callback(f"本地识别失败：{exc}")
            return RecognitionResult("")

    def close(self):
        self._closed = True
        super().close()
        self.engine.close()


class SenseVoiceRecognizer(BaseRecognizer):
    """基于 FunASR 的 SenseVoice 本地识别"""

    MODEL_NAME = "iic/SenseVoiceSmall"

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 model_dir: Optional[Path] = None, device: str = "cpu"):
        super().__init__(status_callback)
        self.device = device
        if model_dir is None:
            self.model_dir = ensure_dir("models") / "sensevoice"
        else:
            self.model_dir = Path(model_dir)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self._model = None

    def name(self) -> str:
        return "SenseVoice"

    def load(self) -> bool:
        if self._ready:
            return True
        try:
            self.status_callback("正在加载 SenseVoice 模型...")
            # 延迟导入，避免未安装时崩溃
            from funasr import AutoModel

            self._model = AutoModel(
                model=self.MODEL_NAME,
                model_revision="master",
                vad_model=None,
                punc_model=None,
                # 指定本地缓存目录
                # FunASR/ModelScope 会优先使用本地已下载模型
            )
            self._ready = True
            self.status_callback("SenseVoice 模型加载完成")
            return True
        except Exception as e:
            self.status_callback(f"SenseVoice 加载失败: {e}")
            return False

    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        if not self._ready or self._model is None:
            if not self.load():
                return RecognitionResult("", 0.0)

        try:
            self.status_callback("正在识别...")
            result = self._model.generate(
                input=str(audio_path),
                language="auto",
                use_itn=True,
            )
            # result 是列表，取第一条
            text = ""
            if result and isinstance(result, list) and len(result) > 0:
                first = result[0]
                if isinstance(first, dict):
                    text = first.get("text", "")
                elif isinstance(first, str):
                    text = first

            # SenseVoice 输出可能带语言标签，如 <|zh|><|NEUTRAL|><|Speech|>...
            text = self._clean_text(text)
            return RecognitionResult(text, confidence=0.9)
        except Exception as e:
            self.status_callback(f"识别失败: {e}")
            return RecognitionResult("", 0.0)

    @staticmethod
    def _clean_text(text: str) -> str:
        """清理 SenseVoice 输出中的特殊标记"""
        import re
        # 移除 <|zh|>、<|en|>、<|NEUTRAL|>、<|Speech|> 等标记
        text = re.sub(r"<\|[^|]+\|>", "", text)
        return text.strip()

    def close(self) -> None:
        super().close()
        self._model = None


class WhisperRecognizer(BaseRecognizer):
    """基于 faster-whisper 的本地识别"""

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 model_size: str = "small", model_dir: Optional[Path] = None,
                 device: str = "cpu", language: Optional[str] = None,
                 vad_filter: bool = True,
                 beam_size: int = 1):
        super().__init__(status_callback)
        self.model_size = model_size
        self.device = device
        # None 表示自动检测语言
        self.beam_size = max(1, min(5, int(beam_size)))
        self.language = normalize_language(language)
        self.vad_filter = vad_filter
        if model_dir is None:
            self.model_dir = ensure_dir("models") / "whisper"
        else:
            self.model_dir = Path(model_dir)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self._model = None

    def name(self) -> str:
        return f"Whisper-{self.model_size}"

    def load(self) -> bool:
        if self._ready:
            return True
        self.status_callback(f"正在加载 Whisper {self.model_size} 模型...")
        from faster_whisper import WhisperModel

        compute_type = "int8" if self.device == "cpu" else "float16"
        kwargs = dict(
            device=self.device,
            compute_type=compute_type,
            download_root=str(self.model_dir),
            # 只用一半核推理：识别结果完全一致，识别期间全机不再被吃满卡死
            cpu_threads=max(1, (os.cpu_count() or 4) // 2),
        )
        # 本地缓存优先：已下载过就完全离线加载，避免镜像站抖动导致启动失败；
        # 本地没有或缓存不完整时再走网络下载。
        for local_only in (True, False):
            stop_poll = None
            if not local_only:
                # 下载进度：首次下载要数分钟，轮询缓存体积增长，让用户看到进度
                stop_poll = threading.Event()

                def _poll(flag=stop_poll):
                    try:
                        while not flag.wait(2.0):
                            total = sum(f.stat().st_size
                                        for f in self.model_dir.rglob("*") if f.is_file())
                            if total:
                                self.status_callback(
                                    f"正在下载 Whisper {self.model_size}..."
                                    f"（已缓存约 {total // 1048576}MB）")
                    except Exception:
                        pass

                threading.Thread(target=_poll, daemon=True).start()
            try:
                self._model = WhisperModel(
                    self.model_size, local_files_only=local_only, **kwargs
                )
                self._ready = True
                src = "本地缓存" if local_only else "网络下载"
                self.status_callback(f"Whisper {self.model_size} 加载完成（{src}）")
                return True
            except Exception as e:
                if local_only:
                    self.status_callback(f"本地无缓存，尝试在线下载 Whisper {self.model_size}...")
                    last_err = e
                else:
                    last_err = e
            finally:
                if stop_poll is not None:
                    stop_poll.set()

        self.status_callback(
            f"Whisper 加载失败: {last_err}。"
            f"如为网络问题，可手动从 https://hf-mirror.com/Systran/faster-whisper-{self.model_size} "
            f"下载模型后放入 models/whisper 目录"
        )
        return False

    # 按语言给模型一个引导提示，显著改善标点与简繁体输出
    _INITIAL_PROMPTS = {
        "zh": "以下是普通话的语音转写，使用简体中文和正确的标点符号。",
        "en": "The following is an English transcription with correct punctuation.",
        "ja": "以下は日本語の音声書き起こしです。",
        "ko": "다음은 한국어 음성 전사입니다.",
    }

    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        if not self._ready or self._model is None:
            if not self.load():
                return RecognitionResult("", 0.0)

        try:
            self.status_callback("正在识别...")
            if self.vad_filter:
                try:
                    text, confidence = self._transcribe(audio_path, use_vad=True)
                except Exception as e:
                    # VAD 模型缺失/加载失败（如打包环境 assets 未带上）不应导致整体失败
                    self.status_callback(f"VAD 不可用({e})，改用无过滤识别")
                    text, confidence = self._transcribe(audio_path, use_vad=False)
                # 注意：VAD 判空时绝不做"无 VAD 重试"——
                # whisper 在静音/噪声上会幻觉出"点赞订阅转发"这类字幕腔文本，
                # 信任 VAD 的判空结果才是正确的（生产事故坑，勿改回）
            else:
                text, confidence = self._transcribe(audio_path, use_vad=False)
            return RecognitionResult(text, confidence=confidence)
        except Exception as e:
            self.status_callback(f"识别失败: {e}")
            return RecognitionResult("", 0.0)

    def _transcribe(self, audio_path: Path, use_vad: bool):
        """执行一次转写，返回 (text, confidence)"""
        prompt = self._INITIAL_PROMPTS.get(self.language or "zh")
        kwargs = dict(
            beam_size=self.beam_size,
            language=self.language,
            initial_prompt=prompt,
            # 不以上一段为条件，避免重复幻觉
            condition_on_previous_text=False,
        )
        if use_vad:
            # VAD 过滤静音段，减少幻听、提高准确率
            kwargs["vad_filter"] = True
            kwargs["vad_parameters"] = dict(
                min_silence_duration_ms=500,
                # 放宽容差，避免轻声/短句被整段丢弃
                threshold=0.3,
                min_speech_duration_ms=100,
                speech_pad_ms=400,
            )
        segments, info = self._model.transcribe(str(audio_path), **kwargs)
        text = "".join(seg.text for seg in segments).strip()
        return text, (getattr(info, "confidence", 0.0) or 0.8)

    def close(self) -> None:
        super().close()
        # 释放 faster-whisper/ctranslate2 占用的内存
        self._model = None


class BaiduRecognizer(BaseRecognizer):
    """百度语音识别 REST API"""

    TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
    API_URL = "https://vop.baidu.com/server_api"

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 app_id: str = "", api_key: str = "", secret_key: str = "",
                 network_route_mode: str = "auto"):
        super().__init__(status_callback)
        self.app_id = app_id
        self.api_key = api_key
        self.secret_key = secret_key
        self._token: Optional[str] = None
        self._token_expire = 0
        self._session = RoutedAPISession(network_route_mode, "baidu-stt")

    def name(self) -> str:
        return "BaiduASR"

    def load(self) -> bool:
        """获取百度 access_token"""
        if not self.api_key or not self.secret_key:
            self.status_callback("百度 API 密钥未配置")
            return False
        if self._token and time.time() < self._token_expire - 60:
            return True

        try:
            params = {
                "grant_type": "client_credentials",
                "client_id": self.api_key,
                "client_secret": self.secret_key,
            }
            resp = self._session.get(self.TOKEN_URL, params=params, timeout=10)
            data = resp.json()
            resp.close()
            self._token = data.get("access_token")
            expires_in = data.get("expires_in", 0)
            self._token_expire = time.time() + int(expires_in)
            self._ready = bool(self._token)
            if self._ready:
                self.status_callback("百度 API 已连接")
            else:
                detail = data.get("error_description") or data.get("error") or data
                self.status_callback(f"百度 API 鉴权失败：请检查 API Key 与 Secret Key（{detail}）")
            return self._ready
        except requests.exceptions.Timeout:
            self.status_callback("百度 API 连接失败：网络超时，请检查网络或稍后重试")
            return False
        except requests.exceptions.ConnectionError:
            self.status_callback("百度 API 连接失败：无法连接服务器，请检查网络")
            return False
        except Exception as e:
            self.status_callback(f"百度 API 连接失败: {e}")
            return False

    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        if not self.load():
            return RecognitionResult("", 0.0)

        try:
            self.status_callback("正在使用百度 API 识别...")
            with open(audio_path, "rb") as f:
                audio_data = f.read()

            params = {"cuid": self.app_id or "voice_input", "token": self._token}
            headers = {"Content-Type": "application/json"}
            payload = {
                "format": "wav",
                "rate": 16000,
                "channel": 1,
                "cuid": self.app_id or "voice_input",
                "token": self._token,
                "speech": base64.b64encode(audio_data).decode(),
                "len": len(audio_data),
            }

            resp = self._session.post(self.API_URL, params=params, headers=headers,
                                 data=json.dumps(payload).encode(), timeout=30)
            data = resp.json()
            resp.close()

            if data.get("err_no") == 0:
                result = data.get("result", [])
                text = "".join(result)
                return RecognitionResult(text, confidence=0.85, raw=data)
            else:
                err_no = data.get("err_no")
                reason = {
                    3301: "识别质量不佳或未检测到有效语音",
                    3302: "鉴权失败，请检查 API Key 与 Secret Key",
                    3305: "音频格式不支持（需 16k 单声道 wav）",
                    3308: "音频过长，请分段录音",
                    3309: "音频文件过大",
                }.get(err_no, f"识别错误({err_no}): {data.get('err_msg')}")
                self.status_callback(f"百度识别失败：{reason}")
                return RecognitionResult("", 0.0, raw=data)
        except requests.exceptions.Timeout:
            self.status_callback("百度识别失败：网络超时，请检查网络或稍后重试")
            return RecognitionResult("", 0.0)
        except requests.exceptions.ConnectionError:
            self.status_callback("百度识别失败：无法连接服务器，请检查网络")
            return RecognitionResult("", 0.0)
        except Exception as e:
            self.status_callback(f"百度识别失败: {e}")
            return RecognitionResult("", 0.0)


    def close(self) -> None:
        super().close()
        self._session.close()


class DashscopeRecognizer(BaseRecognizer):
    """阿里云百炼 DashScope 流式识别（paraformer-realtime-v2）

    走 WebSocket 流式协议：本地 WAV 分帧推送，逐句返回定稿文本，
    无需公网可访问的文件 URL（录音文件识别 Transcription 才需要）。
    dashscope SDK 为可选依赖，未安装时给出去向提示而不是崩溃。
    """

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 api_key: str = "", model: str = "paraformer-realtime-v2",
                 display_name: str = "阿里云百炼"):
        super().__init__(status_callback)
        self.api_key = api_key.strip()
        self.model = model.strip() or "paraformer-realtime-v2"
        self.display_name = display_name

    def name(self) -> str:
        return self.display_name

    def load(self) -> bool:
        """只需 API Key 与 dashscope SDK；首次识别时自然完成鉴权"""
        if not self.api_key:
            self.status_callback(f"{self.display_name} API Key 未配置，请在设置中填写")
            return False
        try:
            import dashscope  # noqa: F401
        except ImportError:
            self.status_callback("未安装 dashscope SDK，请运行: pip install dashscope")
            return False
        self._ready = True
        self.status_callback(f"{self.display_name} 识别已就绪")
        return True

    # 16kHz/16bit 单声道下 100ms 的字节数
    _FRAME_BYTES = 3200

    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        if not self._ready and not self.load():
            return RecognitionResult("", 0.0)

        import dashscope
        from dashscope.audio.asr import Recognition as _DSRecognition

        dashscope.api_key = self.api_key
        try:
            self.status_callback(f"正在使用{self.display_name}识别...")
            recognition = _DSRecognition(
                model=self.model, format="wav", sample_rate=16000,
                callback=None,
            )
            # 同步文件接口会尽快推送 WAV，不再人为等待半个音频时长。
            result = recognition.call(str(audio_path))
            if result.status_code != HTTPStatus.OK:
                error = f"{getattr(result, 'code', '')} {getattr(result, 'message', '')}".strip()
                if "NO_VALID_AUDIO" in error:
                    self.status_callback("说话太短或音量过低，请说满 1 秒以上再试")
                else:
                    self.status_callback(self._humanize_dashscope_error(error))
                return RecognitionResult("", 0.0)
            sentences = result.get_sentence() or []
            if isinstance(sentences, dict):
                sentences = [sentences]
            text = "".join(s.get("text", "") for s in sentences).strip()
            return RecognitionResult(text, confidence=0.9)
        except Exception as e:
            self.status_callback(self._humanize_dashscope_error(str(e)))
            return RecognitionResult("", 0.0)

    def _humanize_dashscope_error(self, msg: str) -> str:
        """阿里 dashscope 错误 → 用户可读原因（密钥/超时两类高频）"""
        low = (msg or "").lower()
        if "401" in low or "invalid api" in low or "invalid_api_key" in low:
            return f"{self.display_name}识别失败：API Key 无效(401)，请检查密钥是否填对"
        if "timeout" in low or "timed out" in low:
            return f"{self.display_name}识别失败：网络超时，请检查网络或稍后重试"
        if "model" in low and ("not exist" in low or "invalid" in low):
            return f"{self.display_name}识别失败：模型名有误，请检查模型配置"
        return f"{self.display_name}识别错误: {msg}"


class OnlineAudioRecognizer(BaseRecognizer):
    """OpenAI 兼容 /audio/transcriptions 接口的在线语音识别

    适用于硅基流动、OpenAI 官方、Groq 等实现了该接口的平台。
    """

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 api_key: str = "", base_url: str = "", model: str = "",
                 display_name: str = "在线识别", network_route_mode: str = "auto"):
        super().__init__(status_callback)
        self.api_key = api_key.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.display_name = display_name
        self.network_route_mode = network_route_mode
        # 长连接复用：免去每次识别的 TCP+TLS 握手（识别器随设置保存整体重建）
        self._session = self._new_session()

    def _new_session(self) -> requests.Session:
        """中止看门狗 nuked 后重建（长连接下次请求自动重握手）"""
        s = RoutedAPISession(self.network_route_mode, "stt")
        s.headers.update({"Authorization": f"Bearer {self.api_key}"})
        return s

    def _get_session(self) -> requests.Session:
        """Reuse the pool; urllib3 discards sockets closed by the peer.

        The old 45-second forced refresh guaranteed a TCP/TLS handshake for
        almost every ordinary dictation.  Only reset after a real failure.
        """
        return self._session

    def _reset_session(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass
        self._session = self._new_session()

    def name(self) -> str:
        return self.display_name

    def load(self) -> bool:
        """在线接口无需加载，密钥存在即就绪（首次识别时自然校验）"""
        if not self.api_key:
            self.status_callback(f"{self.display_name} API Key 未配置，请在设置中填写")
            return False
        self._ready = True
        self.status_callback(f"{self.display_name} 识别已就绪")
        return True

    MAX_ATTEMPTS = 2  # 首次 + 超时/断连自动重试 1 次

    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        if not self._ready and not self.load():
            return RecognitionResult("", 0.0)

        started = time.monotonic()
        for attempt in range(self.MAX_ATTEMPTS):
            if cancel_check and cancel_check():
                return RecognitionResult("", 0.0)
            if attempt > 0:
                self.status_callback("网络波动，正在自动重试...")
            try:
                if attempt == 0:
                    self.status_callback(f"正在使用{self.display_name}识别...")
                def _post():
                    with open(audio_path, "rb") as f:
                        return self._get_session().post(
                            self.base_url + "/audio/transcriptions",
                            files={"file": (audio_path.name, f, "audio/wav")},
                            data={"model": self.model},
                            timeout=(10, 60),
                            voxai_cancel_check=cancel_check,
                        )
                # 取消立即生效：请求"遗弃"在僵尸线程自生自灭，主线程马上回待命态
                resp = call_with_cancel(_post, cancel_check)
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                if resp.status_code == 200 and "text" in data:
                    text = self._clean_tags(data["text"])
                    logging.getLogger("voice_input").info(
                        "[Latency] stage=stt total_ms=%d attempts=%d",
                        round((time.monotonic() - started) * 1000), attempt + 1)
                    return RecognitionResult(text, confidence=0.9, raw=data)

                self.status_callback(self._humanize_error(resp, data))
                return RecognitionResult("", 0.0, raw=data)
            except AbortedByUser:
                return RecognitionResult("", 0.0)
            except requests.exceptions.Timeout as exc:
                if (attempt + 1 < self.MAX_ATTEMPTS
                        and not getattr(exc, "voxai_route_fallback_attempted", False)):
                    self._reset_session()
                    continue
                self.status_callback(f"{self.display_name}识别失败：网络超时，请检查网络或稍后重试")
                return RecognitionResult("", 0.0)
            except requests.exceptions.ConnectionError as exc:
                if (attempt + 1 < self.MAX_ATTEMPTS
                        and not getattr(exc, "voxai_route_fallback_attempted", False)):
                    self._reset_session()
                    continue
                self.status_callback(f"{self.display_name}识别失败：无法连接服务器，请检查 Base URL 与网络")
                return RecognitionResult("", 0.0)
            except Exception as e:
                self.status_callback(f"{self.display_name}识别失败: {e}")
                return RecognitionResult("", 0.0)
        return RecognitionResult("", 0.0)

    def _humanize_error(self, resp, data: dict) -> str:
        """把 HTTP 错误翻译成用户能懂的原因与操作建议（保留细节供排查）"""
        code = resp.status_code
        err = data.get("error", {}) if isinstance(data, dict) else {}
        detail = err.get("message") if isinstance(err, dict) else str(err or data or "")
        mapping = {
            400: "请求参数或模型名有误(400)，请检查模型名",
            401: "API Key 无效(401)，请检查密钥是否填对",
            403: "没有访问权限(403)，请检查 Key 权限或 Base URL",
            404: "接口地址或模型不存在(404)，请检查 Base URL 与模型名",
            413: "音频过长(413)，请分段录音",
            429: "额度不足或被限流(429)，请检查账户余额或稍后重试",
        }
        if code in mapping:
            reason = mapping[code]
        elif code >= 500:
            reason = f"服务端繁忙({code})，请稍后重试"
        else:
            reason = f"请求失败({code})"
        msg = f"{self.display_name}识别失败：{reason}"
        if detail:
            msg += f"（{str(detail)[:80]}）"
        return msg

    @staticmethod
    def _clean_tags(text: str) -> str:
        """剥离 SenseVoice 输出中的特殊标记，如 <|zh|><|HAPPY|><|Speech|>"""
        return re.sub(r"<\|[^|]+\|>", "", text or "").strip()

    def close(self) -> None:
        super().close()
        self._session.close()



# ─── 设置页连通性测试 ─────────────────────────────

def _http_error_text(label: str, resp) -> str:
    """HTTP 状态码 → 用户可读原因（设置页测试连接用）"""
    code = resp.status_code
    mapping = {
        400: "请求参数有误(400)",
        401: "API Key 无效(401)，请检查密钥",
        403: "没有访问权限(403)，请检查 Key 权限或 Base URL",
        404: "接口地址不存在(404)，请检查 Base URL",
        429: "额度不足或被限流(429)，请检查账户余额",
    }
    if code in mapping:
        reason = mapping[code]
    elif code >= 500:
        reason = f"服务端繁忙({code})，请稍后重试"
    else:
        reason = f"请求失败({code})"
    return f"{label}：{reason}"


def test_stt_connection(provider_key: str, entry: dict, timeout: int = 12,
                        network_route_mode: str = "auto"):
    """（设置页用）轻量测试在线识别供应商连通性。

    openai_audio / dashscope：GET /models 验 Base URL + Key；
    baidu：取 access_token 验 API Key + Secret Key。
    返回 (是否成功, 用户可读消息)。
    """
    _k, label, protocol, def_url, def_model = provider_by_key(provider_key)

    if protocol in ("openai_audio", "dashscope"):
        if protocol == "dashscope":
            base = "https://dashscope.aliyuncs.com/compatible-mode/v1"
        else:
            base = (entry.get("base_url", "") or def_url).strip().rstrip("/")
        key = entry.get("api_key", "").strip()
        if not base or not key:
            return False, "未配置完整（Base URL / API Key）"
        try:
            with RoutedAPISession(network_route_mode, "stt-test") as session:
                resp = session.get(base + "/models",
                                   headers={"Authorization": f"Bearer {key}"},
                                   timeout=timeout)
        except requests.exceptions.Timeout:
            return False, "连接超时，请检查网络或 Base URL"
        except requests.exceptions.ConnectionError:
            return False, "无法连接服务器，请检查 Base URL 与网络"
        except Exception as e:
            return False, f"请求异常: {e}"
        if resp.status_code == 200:
            return True, "连接正常，密钥可用"
        return False, _http_error_text(label, resp)

    if protocol == "baidu":
        api_key = entry.get("api_key", "").strip()
        secret_key = entry.get("secret_key", "").strip()
        if not api_key or not secret_key:
            return False, "未配置完整（API Key / Secret Key）"
        try:
            with RoutedAPISession(network_route_mode, "stt-test") as session:
                resp = session.get(BaiduRecognizer.TOKEN_URL, params={
                    "grant_type": "client_credentials",
                    "client_id": api_key,
                    "client_secret": secret_key,
                }, timeout=timeout)
            data = resp.json()
        except requests.exceptions.Timeout:
            return False, "连接超时，请检查网络"
        except requests.exceptions.ConnectionError:
            return False, "无法连接服务器，请检查网络"
        except Exception as e:
            return False, f"请求异常: {e}"
        if data.get("access_token"):
            return True, "连接正常，密钥可用"
        return False, f"鉴权失败：{data.get('error_description') or data}"

    return False, "未知供应商协议"


class OmniAudioRecognizer(BaseRecognizer):
    """阿里 Omni 一体化识别器：多模态音频理解模型一次请求完成识别（+后处理）

    F4 纯转写（recognize）；F5/F6/F7 由 app 直接调 chat_audio 合并完成。
    """

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 api_key: str = "", base_url: str = "", model: str = "",
                 display_name: str = "阿里 Omni 一体化",
                 network_route_mode: str = "auto"):
        super().__init__(status_callback)
        from core.text_refiner import TextRefiner
        self._refiner = TextRefiner(base_url=base_url, api_key=api_key, model=model,
                                    status_callback=status_callback,
                                    network_route_mode=network_route_mode)
        self.display_name = display_name

    def name(self) -> str:
        return self.display_name

    def load(self) -> bool:
        if not self._refiner.available:
            self.status_callback(f"{self.display_name} API Key 未配置，请在设置中填写")
            return False
        self._ready = True
        self.status_callback(f"{self.display_name} 已就绪")
        return True

    def recognize(self, audio_path: Path, cancel_check=None) -> RecognitionResult:
        """纯转写（F4）：一次音频请求出转写文本"""
        if not self._ready and not self.load():
            return RecognitionResult("", 0.0)
        from core.text_refiner import TextRefiner
        self.status_callback(f"正在使用{self.display_name}识别...")
        text = self._refiner.chat_audio(TextRefiner.DEFAULT_TRANSCRIBE_PROMPT, audio_path, cancel_check=cancel_check)
        return RecognitionResult(text or "", 0.9 if text else 0.0)

    def chat_audio(self, system: str, audio_path: Path,
                   stream_callback: Optional[Callable[[str], None]] = None,
                   cancel_check: Optional[Callable[[], bool]] = None) -> Optional[str]:
        """合并模式（F5/F6/F7）：提示词 + 语音一次请求出成品文本"""
        if not self._ready and not self.load():
            return None
        return self._refiner.chat_audio(system, audio_path, stream_callback, cancel_check)


class RecognizerFactory:
    """根据配置创建对应的识别器"""

    @staticmethod
    def _make_whisper(config: dict,
                      status_callback: Optional[Callable[[str], None]]) -> BaseRecognizer:
        root = preview_root()
        if root is not None:
            return PreviewLocalRecognizer(root, model_key(config.get("whisper_model_size", "small")),
                                          config, status_callback)
        return WhisperRecognizer(
            status_callback=status_callback,
            model_size=config.get("whisper_model_size", "small"),
            model_dir=config.get("whisper_model_dir"),
            device=config.get("device", "cpu"),
            language=config.get("input_lang", "auto"),
            vad_filter=config.get("vad_filter", True),
            beam_size=config.get("whisper_beam_size", 1),
        )

    @staticmethod
    def create(recognizer_type: str, config: dict,
               status_callback: Optional[Callable[[str], None]] = None) -> BaseRecognizer:
        if recognizer_type == "sensevoice":
            # funasr/torch 未纳入依赖，回退为 Whisper
            if status_callback:
                status_callback("SenseVoice 依赖未安装，已回退为 Whisper 本地识别")
            return RecognizerFactory._make_whisper(config, status_callback)

        # 旧版扁平值兼容：siliconflow/openai_stt/baidu → online + 对应供应商
        legacy_provider = legacy_provider_of(recognizer_type)
        if recognizer_type == "online" or legacy_provider:
            key = legacy_provider or active_stt_key(config)
            providers = normalize_stt_providers(config)
            entry = providers.get(key, {})
            _k, label, protocol, def_url, def_model = provider_by_key(key)
            if protocol == "baidu":
                return BaiduRecognizer(
                    status_callback=status_callback,
                    app_id=entry.get("app_id", ""),
                    api_key=entry.get("api_key", ""),
                    secret_key=entry.get("secret_key", ""),
                    network_route_mode=config.get("network_route_mode", "auto"),
                )
            if protocol == "dashscope":
                return DashscopeRecognizer(
                    status_callback=status_callback,
                    api_key=entry.get("api_key", ""),
                    model=entry.get("model", "") or def_model,
                    display_name=label,
                )
            if protocol == "omni_audio":
                # 阿里 Omni 一体化：多模态音频理解，识别+后处理一次请求
                return OmniAudioRecognizer(
                    status_callback=status_callback,
                    api_key=entry.get("api_key", ""),
                    base_url=entry.get("base_url", "") or def_url,
                    model=entry.get("model", "") or def_model,
                    display_name=label,
                    network_route_mode=config.get("network_route_mode", "auto"),
                )
            # openai_audio：OpenAI 兼容 /audio/transcriptions 接口
            return OnlineAudioRecognizer(
                status_callback=status_callback,
                api_key=entry.get("api_key", ""),
                base_url=entry.get("base_url", "") or def_url,
                model=entry.get("model", "") or def_model,
                display_name=f"{label}-在线",
                network_route_mode=config.get("network_route_mode", "auto"),
            )

        # whisper 及未知类型一律使用 Whisper 本地识别
        return RecognizerFactory._make_whisper(config, status_callback)
