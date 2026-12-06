"""Per-request API routing without changing Windows or Clash configuration."""

from __future__ import annotations

import ipaddress
import logging
import os
import threading
import time
from urllib.parse import urlsplit

import requests
from requests.utils import get_environ_proxies, select_proxy
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError


ROUTE_LABELS = {
    "auto": "自动（国内API优先直连）",
    "system": "跟随系统代理",
    "direct": "全部直连",
}
# Exact API hosts only: unknown/custom gateways retain the user's proxy route.
DIRECT_API_HOSTS = frozenset({
    "api.siliconflow.cn", "open.bigmodel.cn", "dashscope.aliyuncs.com",
    "api.deepseek.com", "api.moonshot.cn", "ark.cn-beijing.volces.com",
    "aip.baidubce.com", "vop.baidu.com",
})
_logger = logging.getLogger("voice_input")


def normalize_route_mode(value) -> str:
    value = str(value or "")
    return value if value in ROUTE_LABELS else "auto"


def prefers_direct(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in DIRECT_API_HOSTS or host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _connect_failure(exc) -> bool:
    """Only retry a route when the server could not have received the body."""
    if isinstance(exc, requests.exceptions.SSLError):
        return False
    pending, seen = [exc], set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (requests.exceptions.ConnectTimeout,
                                NewConnectionError, ConnectTimeoutError)):
            return True
        for nested in (getattr(current, "reason", None),
                       getattr(current, "__cause__", None),
                       getattr(current, "__context__", None),
                       *getattr(current, "args", ())):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


def _quick_connect(timeout):
    if isinstance(timeout, tuple) and len(timeout) == 2:
        connect, read = timeout
        return (min(4.0, float(connect)) if connect is not None else 4.0, read)
    if isinstance(timeout, (int, float)):
        return min(4.0, float(timeout)), timeout
    return timeout


class RoutedAPISession(requests.Session):
    """Keep connection pools, route per host, and never race paid requests."""

    def __init__(self, route_mode: str = "auto", stage: str = "api"):
        super().__init__()
        self.route_mode = normalize_route_mode(route_mode)
        self.stage = stage
        # Resolve system proxies explicitly for each send. Never toggle this
        # shared flag mid-request; recordings can have background workers.
        self.trust_env = False
        ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
        if ca_bundle:
            self.verify = ca_bundle
        self._proxy_fallback_until = {}
        self._request_context = threading.local()

    def request(self, method, url, **kwargs):
        previous = getattr(self._request_context, "cancel_check", None)
        self._request_context.cancel_check = kwargs.pop("voxai_cancel_check", None)
        try:
            return super().request(method, url, **kwargs)
        finally:
            self._request_context.cancel_check = previous

    def send(self, request, **kwargs):
        host = (urlsplit(request.url).hostname or "").lower()
        proxies = get_environ_proxies(request.url)
        proxy_available = bool(select_proxy(request.url, proxies))
        fingerprint = (host, tuple(sorted(proxies.items())))
        domestic = prefers_direct(request.url)
        cached_proxy = self._proxy_fallback_until.get(fingerprint, 0) > time.monotonic()
        direct = self.route_mode == "direct" or (
            self.route_mode == "auto" and domestic and not cached_proxy)
        route = "direct" if direct else "system"
        kwargs["proxies"] = {} if direct else proxies
        original_timeout = kwargs.get("timeout")
        can_fallback = (
            self.route_mode == "auto" and domestic and direct and proxy_available
            and isinstance(request.body, (type(None), str, bytes, bytearray)))
        if can_fallback:
            kwargs["timeout"] = _quick_connect(original_timeout)
        started = time.monotonic()
        try:
            try:
                response = super().send(request, **kwargs)
            except requests.exceptions.ConnectionError as exc:
                cancelled = getattr(self._request_context, "cancel_check", None)
                failed_request = getattr(exc, "request", None)
                if (not can_fallback or not _connect_failure(exc)
                        or (failed_request is not None
                            and failed_request.url != request.url)
                        or (cancelled and cancelled())):
                    raise
                _logger.info(
                    "[Network] stage=%s host=%s direct_connect_failed=%s fallback=system",
                    self.stage, host, type(exc).__name__)
                kwargs["proxies"] = proxies
                kwargs["timeout"] = original_timeout
                route = "system-fallback"
                try:
                    response = super().send(request, **kwargs)
                except requests.exceptions.RequestException as fallback_error:
                    # The recognizer/refiner already has one retry budget.
                    # Do not multiply it into four uploads after route fallback.
                    fallback_error.voxai_route_fallback_attempted = True
                    raise
                self._proxy_fallback_until = {
                    key: until for key, until in self._proxy_fallback_until.items()
                    if until > time.monotonic()}
                self._proxy_fallback_until[fingerprint] = time.monotonic() + 300
            _logger.info(
                "[Network] stage=%s host=%s mode=%s route=%s system_proxy=%s "
                "response_ms=%d status=%s",
                self.stage, host, self.route_mode, route, proxy_available,
                round((time.monotonic() - started) * 1000), response.status_code)
            return response
        except requests.exceptions.RequestException as exc:
            # Do not log URLs, proxy credentials, headers, audio or transcript.
            _logger.info(
                "[Network] stage=%s host=%s mode=%s route=%s elapsed_ms=%d error=%s",
                self.stage, host, self.route_mode, route,
                round((time.monotonic() - started) * 1000), type(exc).__name__)
            raise
