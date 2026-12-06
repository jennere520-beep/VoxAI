"""Context-aware F7 adapter layered on the stable TextRefiner transport."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Callable, Optional
from urllib.parse import urlsplit

import requests

from core.abort_watch import AbortedByUser, call_with_cancel
from core.conversation import ConversationContext, LLMResult, ToolSource
from core.text_refiner import TextRefiner


class ConversationTextRefiner(TextRefiner):
    """Adds multi-turn messages and provider-native web search without touching other modes."""

    @staticmethod
    def compile_context_system(display_prompt: str, scene_prompt: str) -> str:
        """Compile the scene into the primary F7 contract for normal and tool-assisted calls."""
        return TextRefiner.compile_transmission_prompt(
            "ask", display_prompt, scene_prompt)

    def __init__(self, *args, provider_key: str = "", prompt_cache_mode: str = "auto", **kwargs):
        super().__init__(*args, **kwargs)
        self.provider_key = (provider_key or "").strip().lower()
        self.prompt_cache_mode = (prompt_cache_mode or "auto").strip().lower()
        self._conversation_usage = {}
        self._conversation_sources = ()
        self._conversation_http_status = 0

    def ask_with_context(self, context: ConversationContext, source_text: str,
                         native_search: str = "",
                         stream_callback: Optional[Callable[[str], None]] = None,
                         cancel_check: Optional[Callable[[], bool]] = None) -> Optional[LLMResult]:
        if not self.available or not context or not context.messages or not source_text:
            return None
        self._conversation_usage = {}
        self._conversation_sources = ()
        self._conversation_http_status = 0
        if native_search == "openai":
            text = self._responses_web_search(
                list(context.messages), stream_callback, cancel_check, source_text)
        elif native_search == "aliyun":
            text = self._dashscope_web_search(
                list(context.messages), stream_callback, cancel_check, source_text)
        else:
            payload = {
                "model": self.model,
                "messages": list(context.messages),
                "stream": True,
            }
            if not self._uses_fixed_sampling_parameters():
                payload["temperature"] = 0.3
            text = self._stream_request(payload, stream_callback, cancel_check,
                                        task="ask", source_text=source_text)
        if not text:
            return None
        details = (self._conversation_usage.get("prompt_tokens_details") or
                   self._conversation_usage.get("input_tokens_details") or {})
        return LLMResult(
            text=text, sources=tuple(self._conversation_sources),
            usage=dict(self._conversation_usage),
            cached=bool(details.get("cached_tokens", 0)),
        )

    def _on_stream_event(self, data) -> None:
        if not isinstance(data, dict):
            return
        usage = data.get("usage")
        if isinstance(usage, dict):
            self._conversation_usage = usage
        sources = list(self._conversation_sources)
        seen = {source.url for source in sources}
        for source in self._collect_sources(data):
            if source.url not in seen:
                seen.add(source.url)
                sources.append(source)
        self._conversation_sources = tuple(sources[:5])

    def _collect_sources(self, value) -> tuple:
        found = []
        seen = set()

        def walk(item):
            if isinstance(item, dict):
                url = item.get("url") or item.get("link")
                if isinstance(url, str) and url.startswith("https://") and url not in seen:
                    seen.add(url)
                    found.append(ToolSource(
                        title=str(item.get("title") or item.get("name") or "联网来源")[:160],
                        url=url[:1000],
                        snippet=str(item.get("snippet") or item.get("content") or "")[:600],
                        published_at=str(item.get("published_at") or item.get("publish_date") or "")[:64],
                        provider=self.provider_key or "native_search",
                        retrieved_at=time.time(),
                    ))
                for child in item.values():
                    walk(child)
            elif isinstance(item, list):
                for child in item:
                    walk(child)

        walk(value)
        return tuple(found[:5])

    def _dashscope_web_search(self, messages, stream_callback, cancel_check,
                                source_text: str) -> Optional[str]:
        parsed = urlsplit(self.base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            self.status_callback("阿里百炼联网搜索要求 HTTPS 接口地址")
            return None
        endpoint = (
            f"https://{parsed.netloc}/api/v1/services/aigc/text-generation/generation")
        payload = {
            "model": self.model,
            "input": {"messages": messages},
            "parameters": {
                "enable_search": True,
                "incremental_output": True,
                "result_format": "message",
                "search_options": {
                    "enable_source": True,
                    "prepend_search_result": True,
                },
            },
        }
        try:
            return call_with_cancel(
                lambda: self._dashscope_attempt(
                    endpoint, payload, stream_callback, cancel_check, source_text),
                cancel_check,
            )
        except AbortedByUser:
            return None

    def _dashscope_attempt(self, endpoint, payload, stream_callback, cancel_check,
                           source_text: str) -> Optional[str]:
        parts = []
        seen = set()
        sources = []
        last_emit = 0.0
        try:
            response = self._session.post(
                endpoint, json=payload, stream=True,
                headers={"X-DashScope-SSE": "enable"},
                timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
            )
        except requests.RequestException as exc:
            self.status_callback(f"阿里百炼联网搜索失败: {exc}")
            return None
        try:
            self._conversation_http_status = response.status_code
            if response.status_code != 200:
                self.status_callback(self._humanize_http_error(response))
                return None
            response.encoding = "utf-8"
            for line in response.iter_lines(decode_unicode=True, chunk_size=1):
                if cancel_check and cancel_check():
                    return None
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].lstrip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                usage = data.get("usage")
                if isinstance(usage, dict):
                    self._conversation_usage = usage
                output = data.get("output") or {}
                search_info = output.get("search_info") or {}
                for row in (search_info.get("search_results") or [])[:10]:
                    url = str(row.get("url") or row.get("link") or "")
                    if not url.startswith("https://") or url in seen:
                        continue
                    seen.add(url)
                    sources.append(ToolSource(
                        title=str(row.get("title") or row.get("site_name") or "联网来源")[:160],
                        url=url[:1000],
                        snippet=str(row.get("snippet") or row.get("content") or "")[:600],
                        published_at=str(row.get("publish_time") or row.get("published_at") or "")[:64],
                        provider="aliyun", retrieved_at=time.time(),
                    ))
                choice = (output.get("choices") or [{}])[0]
                piece = ((choice.get("message") or {}).get("content") or "")
                if piece:
                    parts.append(piece)
                    now = time.monotonic()
                    if stream_callback and now - last_emit >= 0.04:
                        stream_callback("".join(parts))
                        last_emit = now
            if cancel_check and cancel_check():
                return None
            self._conversation_sources = tuple(sources[:5])
            total = TextRefiner._sanitize_output("".join(parts).strip(), "ask", source_text)
            if total and stream_callback:
                stream_callback(total)
            return total or None
        except requests.RequestException as exc:
            self.status_callback(f"阿里百炼联网搜索中断: {exc}")
            return None
        finally:
            response.close()

    def _responses_web_search(self, messages, stream_callback, cancel_check,
                              source_text: str) -> Optional[str]:
        static_prefix = json.dumps(messages[:1], ensure_ascii=False, sort_keys=True)
        payload = {
            "model": self.model,
            "input": messages,
            "tools": [{"type": "web_search"}],
            "stream": True,
        }
        if self.prompt_cache_mode != "off":
            payload["prompt_cache_key"] = "voxai-r14-" + hashlib.sha256(
                static_prefix.encode("utf-8")).hexdigest()[:24]
        def attempt():
            text = self._responses_attempt(
                payload, stream_callback, cancel_check, source_text)
            if not text and self._conversation_http_status == 400 and "prompt_cache_key" in payload:
                # Older Responses-compatible gateways may reject this optional cache hint.
                payload.pop("prompt_cache_key", None)
                text = self._responses_attempt(
                    payload, stream_callback, cancel_check, source_text)
            return text

        try:
            return call_with_cancel(attempt, cancel_check)
        except AbortedByUser:
            return None

    def _responses_attempt(self, payload, stream_callback, cancel_check,
                           source_text: str) -> Optional[str]:
        endpoint = self.base_url.rstrip("/") + "/responses"
        parts = []
        sources = []
        last_emit = 0.0
        try:
            response = self._session.post(
                endpoint, json=payload, stream=True,
                timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
            )
        except requests.RequestException as exc:
            self.status_callback(f"联网搜索失败: {exc}")
            return None
        try:
            self._conversation_http_status = response.status_code
            if response.status_code != 200:
                self.status_callback(self._humanize_http_error(response))
                return None
            response.encoding = "utf-8"
            event_data = []

            def handle(raw: str):
                nonlocal last_emit
                if not raw or raw == "[DONE]" or (cancel_check and cancel_check()):
                    return
                try:
                    data = json.loads(raw)
                except ValueError:
                    return
                event_type = data.get("type", "")
                if event_type == "response.output_text.delta":
                    piece = data.get("delta") or ""
                    if piece:
                        parts.append(piece)
                        now = time.monotonic()
                        if stream_callback and now - last_emit >= 0.04:
                            stream_callback("".join(parts))
                            last_emit = now
                if event_type in {"response.completed", "response.done"}:
                    completed = data.get("response") or data
                    self._conversation_usage = completed.get("usage") or {}
                sources.extend(self._collect_sources(data))

            for line in response.iter_lines(decode_unicode=True, chunk_size=1):
                if cancel_check and cancel_check():
                    return None
                if not line:
                    if event_data:
                        handle("\n".join(event_data))
                        event_data.clear()
                    continue
                if line.startswith("data:"):
                    event_data.append(line[5:].lstrip())
            if event_data:
                handle("\n".join(event_data))
            if cancel_check and cancel_check():
                return None
            unique = []
            seen = set()
            for source in sources:
                if source.url not in seen:
                    seen.add(source.url)
                    unique.append(source)
            self._conversation_sources = tuple(unique[:5])
            total = TextRefiner._sanitize_output("".join(parts).strip(), "ask", source_text)
            if total and stream_callback:
                stream_callback(total)
            return total or None
        except requests.RequestException as exc:
            self.status_callback(f"联网搜索中断: {exc}")
            return None
        finally:
            response.close()
