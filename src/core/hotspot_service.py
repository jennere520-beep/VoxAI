"""RSS hotspot digest with safe article links and bounded offline cache."""
from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path


@dataclass(frozen=True)
class HotspotArticle:
    title: str
    url: str = ""
    summary: str = ""
    source: str = ""
    published: str = ""


@dataclass(frozen=True)
class HotspotResult:
    ok: bool
    text: str
    headlines: tuple = ()
    articles: tuple = ()
    cached: bool = False
    fetched_at: float = 0.0


class HotspotService:
    CACHE_SECONDS = 15 * 60
    MAX_DOWNLOAD_BYTES = 1024 * 1024
    MAX_ARTICLES = 8

    def __init__(self, cache_path: Path, opener=None):
        self.cache_path = Path(cache_path)
        self._opener = opener or urllib.request.urlopen

    @staticmethod
    def safe_url(value: str) -> str:
        clean = html.unescape(str(value or "").strip())[:2048]
        try:
            parsed = urllib.parse.urlsplit(clean)
        except ValueError:
            return ""
        if (parsed.scheme.casefold() not in {"http", "https"}
                or not parsed.hostname or parsed.username is not None
                or parsed.password is not None):
            return ""
        return urllib.parse.urlunsplit(parsed)

    @classmethod
    def article_url(cls, value: str) -> str:
        """Resolve Bing RSS wrappers to the original HTTP(S) article URL."""
        safe = cls.safe_url(value)
        if not safe:
            return ""
        parsed = urllib.parse.urlsplit(safe)
        host = str(parsed.hostname or "").casefold()
        if ((host == "bing.com" or host.endswith(".bing.com"))
                and parsed.path.casefold().endswith("/news/apiclick.aspx")):
            try:
                wrapped = urllib.parse.parse_qs(
                    parsed.query, keep_blank_values=False,
                    max_num_fields=100).get("url", ())
            except ValueError:
                wrapped = ()
            if wrapped:
                direct = cls.safe_url(wrapped[0])
                if direct:
                    return direct
        return safe

    @classmethod
    def domain_for(cls, value: str) -> str:
        safe = cls.article_url(value)
        if not safe:
            return ""
        try:
            return urllib.parse.urlsplit(safe).netloc.casefold().removeprefix("www.")
        except ValueError:
            return ""

    @staticmethod
    def _clean_text(value: str, limit: int) -> str:
        source = html.unescape(str(value or ""))
        source = re.sub(r"<[^>]+>", " ", source)
        source = " ".join(source.split())
        return source[:limit]

    @staticmethod
    def _published(value: str) -> str:
        clean = " ".join(str(value or "").split())[:100]
        if not clean:
            return ""
        try:
            parsed = parsedate_to_datetime(clean)
            return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OverflowError):
            return clean[:40]

    @staticmethod
    def _child_text(item, *names: str) -> str:
        wanted = {name.casefold() for name in names}
        for child in list(item):
            local_name = str(child.tag).rsplit("}", 1)[-1].casefold()
            if local_name in wanted:
                return str(child.text or "")
        return ""

    @classmethod
    def _article_from_payload(cls, value) -> HotspotArticle | None:
        if isinstance(value, str):
            title = cls._clean_text(value, 120)
            return HotspotArticle(title) if title else None
        if not isinstance(value, dict):
            return None
        title = cls._clean_text(value.get("title", ""), 120)
        if not title:
            return None
        url = cls.article_url(value.get("url", ""))
        source = cls._clean_text(value.get("source", ""), 60)
        if not source:
            source = cls.domain_for(url)
        return HotspotArticle(
            title=title, url=url,
            summary=cls._clean_text(value.get("summary", ""), 280),
            source=source,
            published=cls._clean_text(value.get("published", ""), 40))

    def _load_cache(self) -> dict:
        if not self.cache_path.is_file():
            return {}
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return {}
            raw_items = payload.get("articles")
            if not isinstance(raw_items, list):
                raw_items = payload.get("headlines")
            if not isinstance(raw_items, list):
                return {}
            articles = [self._article_from_payload(item) for item in raw_items]
            payload["_articles"] = [item for item in articles if item is not None]
            return payload
        except (OSError, ValueError, TypeError):
            return {}

    def _save_cache(self, articles: list[HotspotArticle], query: str,
                    fetched_at: float) -> None:
        payload = {
            "schema": 2,
            "fetched_at": fetched_at,
            "query": query,
            "headlines": [item.title for item in articles[:self.MAX_ARTICLES]],
            "articles": [asdict(item) for item in articles[:self.MAX_ARTICLES]],
        }
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_name(self.cache_path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.cache_path)

    @classmethod
    def _format(cls, articles: list[HotspotArticle], cached: bool,
                fetched_at: float) -> str:
        stamp = time.strftime("%m-%d %H:%M", time.localtime(fetched_at))
        heading = (f"热点新闻 · {stamp}（离线缓存）" if cached
                   else f"热点新闻 · {stamp}")
        lines = [heading]
        for index, article in enumerate(articles[:3]):
            lines.append(f"{index + 1}. {article.title}")
            source = article.source or "来源未标注"
            domain = cls.domain_for(article.url) or "旧缓存暂无链接"
            lines.append(f"   来源：{source}｜链接：{domain}")
        if cached:
            lines.append("网络暂不可用；点击“热点详情”可查看缓存内容和已有链接。")
        else:
            lines.append("点击“热点详情”查看摘要与全部链接，或用编号按钮直接打开原文。")
        return "\n".join(lines)

    @classmethod
    def _parse_rss(cls, data: bytes) -> list[HotspotArticle]:
        root = ET.fromstring(data)
        articles = []
        seen = set()
        for item in root.findall(".//item"):
            title = cls._clean_text(cls._child_text(item, "title"), 120)
            if not title or title.casefold() in seen:
                continue
            seen.add(title.casefold())
            url = cls.article_url(cls._child_text(item, "link"))
            if not url:
                url = cls.article_url(cls._child_text(item, "guid"))
            source = cls._clean_text(
                cls._child_text(item, "source", "provider"), 60)
            if not source:
                source = cls.domain_for(url)
            article = HotspotArticle(
                title=title,
                url=url,
                summary=cls._clean_text(
                    cls._child_text(item, "description", "summary"), 280),
                source=source,
                published=cls._published(
                    cls._child_text(item, "pubdate", "published", "date")),
            )
            articles.append(article)
            if len(articles) >= cls.MAX_ARTICLES:
                break
        return articles

    @staticmethod
    def _result(articles: list[HotspotArticle], cached: bool,
                fetched_at: float) -> HotspotResult:
        return HotspotResult(
            True, HotspotService._format(articles, cached, fetched_at),
            headlines=tuple(item.title for item in articles),
            articles=tuple(articles), cached=cached, fetched_at=fetched_at)

    def fetch(self, query: str = "今日热点", force: bool = False) -> HotspotResult:
        cleaned = " ".join(str(query or "今日热点").split())[:60]
        cache = self._load_cache()
        cached_at = float(cache.get("fetched_at") or 0)
        cached_articles = list(cache.get("_articles") or [])
        same_query = str(cache.get("query") or "") == cleaned
        if (not force and same_query and cached_articles
                and time.time() - cached_at <= self.CACHE_SECONDS):
            return self._result(cached_articles, False, cached_at)
        url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({
            "q": cleaned, "format": "rss", "setlang": "zh-hans"})
        request = urllib.request.Request(
            url, headers={"User-Agent": "VoxAI/4.0 RSS Reader"})
        try:
            with self._opener(request, timeout=6) as response:
                data = response.read(self.MAX_DOWNLOAD_BYTES + 1)
            if len(data) > self.MAX_DOWNLOAD_BYTES:
                raise ValueError("RSS response too large")
            articles = self._parse_rss(data)
            if not articles:
                raise ValueError("RSS contains no headlines")
            fetched_at = time.time()
            self._save_cache(articles, cleaned, fetched_at)
            return self._result(articles, False, fetched_at)
        except (OSError, ValueError, ET.ParseError):
            if cached_articles:
                return self._result(cached_articles, True, cached_at)
            return HotspotResult(
                False, "热点信息暂时获取失败，且本机还没有可用缓存；请检查网络后重试。")
