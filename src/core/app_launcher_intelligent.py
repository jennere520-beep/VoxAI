"""Cross-vendor app aliases, categories and conversational selection."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from core.app_knowledge import (
    PRODUCTS, PRODUCT_BY_ID, AppDescriptor, category_label, describe_entry,
    descriptor_from_payload, resolve_query, serialize_descriptor,
)
from core.app_launcher_impl import AppMatch, LaunchDecision, normalize_app_name
from core.app_launcher_scoring_impl import AppCatalog as _AppCatalog
from core.app_launcher_scoring_impl import AppLauncher as _AppLauncher


PENDING_SECONDS = 45.0
FUZZY_PRODUCT_MIN = 0.78
FUZZY_PRODUCT_DIRECT = 0.87
WEAK_LOCAL_SUGGESTION = 0.50


def _target_key(target: str) -> str:
    return os.path.normcase(str(target or "").strip())


_PRODUCT_VERSION_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
_PRODUCT_EDITION_RE = re.compile(r"(?:beta|preview|测试版|预览版)", re.IGNORECASE)


def _product_variant(descriptor) -> tuple[str, str]:
    """Return edition/version labels used only to preserve real installations."""
    source = " ".join((
        str(descriptor.entry.name or ""),
        str(descriptor.entry.target or ""),
        str(descriptor.canonical_name or ""),
    ))
    edition = "beta" if _PRODUCT_EDITION_RE.search(source) else "regular"
    version = ""
    matched = _PRODUCT_VERSION_RE.search(source)
    if matched:
        version = matched.group(1)
    return edition, version


class AppCatalog(_AppCatalog):
    """Existing trusted catalog plus a replaceable intelligence snapshot."""

    def __init__(self, db_path=None, entries=None):
        self._intelligence_lock = threading.RLock()
        self._descriptor_snapshot = {}
        self._entry_snapshot = ()
        super().__init__(db_path=db_path, entries=entries)
        self._init_intelligence_database()
        self._load_intelligence_snapshot()

    def _init_intelligence_database(self) -> None:
        if self.db_path is None:
            return
        with self._connect() as connection:
            connection.executescript(
                "create table if not exists app_metadata ("
                "target text primary key, payload text not null, "
                "updated_at integer not null);"
                "create table if not exists app_preferences ("
                "scope text primary key, target text not null, "
                "updated_at integer not null);"
            )

    def _cached_metadata(self) -> dict:
        if self.db_path is None:
            return {}
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "select target,payload from app_metadata").fetchall()
            cached = {}
            for row in rows:
                try:
                    cached[_target_key(row["target"])] = json.loads(row["payload"])
                except (TypeError, ValueError):
                    continue
            return cached
        except Exception:
            return {}

    def _load_intelligence_snapshot(self) -> None:
        entries = tuple(self._entries)
        cached = self._cached_metadata()
        descriptors = {}
        for entry in entries:
            key = _target_key(entry.target)
            payload = cached.get(key)
            descriptors[key] = (
                descriptor_from_payload(entry, payload)
                if isinstance(payload, dict) else describe_entry(entry))
        with self._intelligence_lock:
            self._entry_snapshot = entries
            self._descriptor_snapshot = descriptors

    @property
    def entries(self) -> tuple:
        snapshot = getattr(self, "_entry_snapshot", ())
        return snapshot if snapshot else tuple(self._entries)

    @property
    def descriptors(self) -> tuple[AppDescriptor, ...]:
        with self._intelligence_lock:
            return tuple(self._descriptor_snapshot.values())

    def descriptor_for(self, entry) -> AppDescriptor:
        key = _target_key(entry.target)
        with self._intelligence_lock:
            descriptor = self._descriptor_snapshot.get(key)
        return descriptor or describe_entry(entry)

    def _save_descriptors(self, descriptors: dict) -> None:
        if self.db_path is None:
            return
        now = int(time.time())
        rows = [
            (descriptor.entry.target,
             json.dumps(serialize_descriptor(descriptor), ensure_ascii=False,
                        separators=(",", ":")), now)
            for descriptor in descriptors.values()
        ]
        with self._connect() as connection:
            connection.execute("delete from app_metadata")
            connection.executemany(
                "insert into app_metadata(target,payload,updated_at) values(?,?,?)",
                rows)

    def refresh(self, manual_entries=None) -> int:
        count = super().refresh(manual_entries)
        entries = tuple(self._entries)
        descriptors = {
            _target_key(entry.target): describe_entry(entry, inspect_file=True)
            for entry in entries
        }
        self._save_descriptors(descriptors)
        with self._intelligence_lock:
            self._entry_snapshot = entries
            self._descriptor_snapshot = descriptors
        return count

    def preference(self, scope: str) -> str:
        if self.db_path is None or not scope:
            return ""
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "select target from app_preferences where scope=?",
                    (str(scope),)).fetchone()
            return str(row["target"] or "") if row else ""
        except Exception:
            return ""

    def set_preference(self, scope: str, target: str) -> None:
        if self.db_path is None or not scope or not target:
            return
        with self._connect() as connection:
            connection.execute(
                "insert into app_preferences(scope,target,updated_at) values(?,?,?) "
                "on conflict(scope) do update set target=excluded.target,"
                "updated_at=excluded.updated_at",
                (str(scope), str(target), int(time.time())))

    def clear_preference(self, scope: str) -> None:
        if self.db_path is None or not scope:
            return
        with self._connect() as connection:
            connection.execute(
                "delete from app_preferences where scope=?", (str(scope),))


class AppLauncher(_AppLauncher):
    """Resolve aliases/categories before the existing safe fuzzy launcher."""

    def __init__(self, catalog, start_file=None, popen=None):
        self._pending_context = None
        self._pending_deadline = 0.0
        super().__init__(catalog, start_file=start_file, popen=popen)

    def _dedupe(self, matches) -> tuple:
        """Collapse duplicate discovery routes without hiding real variants."""
        found = []
        seen_targets = set()
        seen_products = set()
        for match in matches:
            target = _target_key(match.entry.target)
            if not target or target in seen_targets:
                continue
            descriptor = self.catalog.descriptor_for(match.entry)
            edition, version = _product_variant(descriptor)
            if descriptor.product_id:
                identity = ("product", descriptor.product_id, edition, version)
            else:
                display_name = normalize_app_name(
                    descriptor.canonical_name or match.entry.name)
                identity = ("name", display_name, edition, version)
            if identity in seen_products:
                continue
            seen_targets.add(target)
            seen_products.add(identity)
            found.append(match)
        return tuple(found)

    def find(self, query: str, limit: int = 5) -> tuple:
        """Search real entries plus canonical names, market aliases and acronyms."""
        cleaned = self.extract_query(query)
        matches = []
        descriptors = tuple(getattr(self.catalog, "descriptors", ()) or ())
        if not descriptors:
            return super().find(query, limit=limit)
        for descriptor in descriptors:
            entry = descriptor.entry
            names = [
                entry.name, Path(entry.target).stem, entry.description,
                descriptor.canonical_name, descriptor.vendor,
                *descriptor.aliases, *descriptor.search_terms,
                *self.catalog.aliases_for(entry),
            ]
            scored = [(self._score(cleaned, name), name)
                      for name in names if str(name or "").strip()]
            if not scored:
                continue
            score, matched_name = max(scored, key=lambda item: item[0])
            matches.append(AppMatch(entry, round(score, 4), str(matched_name)))
        matches.sort(key=lambda item: (
            -item.score, len(item.entry.name), item.entry.name.casefold()))
        return self._dedupe(matches)[:max(1, int(limit))]

    def _fuzzy_products(self, query: str) -> tuple:
        ranked = []
        for product in PRODUCTS:
            names = (*product.aliases, *product.identifiers)
            score = max((self._score(query, name) for name in names if name),
                        default=0.0)
            if score >= FUZZY_PRODUCT_MIN:
                ranked.append((round(score, 4), product))
        ranked.sort(key=lambda item: (
            -item[0], len(item[1].canonical_name), item[1].canonical_name.casefold()))
        return tuple(ranked)

    def _decide_fuzzy_product(self, query: str, execute: bool):
        ranked = self._fuzzy_products(query)
        if not ranked:
            return None
        best_score, best_product = ranked[0]
        second_score = ranked[1][0] if len(ranked) > 1 else 0.0
        product_rows = tuple(
            item for item in ranked
            if item[0] >= max(FUZZY_PRODUCT_MIN, best_score - 0.07))
        product_ids = tuple(item[1].product_id for item in product_rows)
        matches = self._matches_for_products(product_ids)
        strong = (best_score >= FUZZY_PRODUCT_DIRECT and
                  best_score - second_score >= 0.06)
        if not matches:
            if strong:
                return LaunchDecision(
                    "not_found",
                    f"我把“{query}”校正为“{best_product.canonical_name}”，"
                    "但电脑中没有找到已安装版本。",
                    query)
            return None

        label = (best_product.canonical_name if len(product_rows) == 1 else
                 " / ".join(item[1].canonical_name for item in product_rows))
        scope = "fuzzy-product:" + "+".join(product_ids)
        if strong:
            prefix = f"已将“{query}”校正为“{best_product.canonical_name}”；"
            return self._unique_or_pending(
                matches, query, kind="fuzzy", scope=scope, label=label,
                execute=execute, receipt_prefix=prefix)

        decision = self._begin_pending(
            matches, query, kind="fuzzy", scope=scope, label=label)
        message = (
            f"没有完全匹配“{query}”，可能是“{label}”。\n"
            f"{self._choice_labels(decision.choices)}\n"
            "请点击选项，或直接说序号、软件全名或“取消”。")
        return LaunchDecision(
            "confirm", message, query, decision.match, decision.choices)

    def _weak_local_suggestion(self, query: str):
        matches = self.find(query, limit=8)
        if not matches or matches[0].score < WEAK_LOCAL_SUGGESTION:
            return None
        floor = max(WEAK_LOCAL_SUGGESTION, matches[0].score - 0.10)
        choices = tuple(item for item in matches[:3] if item.score >= floor)
        if not choices:
            return None
        decision = self._begin_pending(
            choices, query, kind="similar", scope="", label="相似软件")
        message = (
            f"没有完全匹配“{query}”，本机有以下相似软件：\n"
            f"{self._choice_labels(decision.choices)}\n"
            "是否打开？请点击选项，或说序号、软件全名或“取消”。")
        return LaunchDecision(
            "confirm", message, query, decision.match, decision.choices)

    def ai_candidates(self, text: str, limit: int = 8) -> tuple:
        """Return only installed, trusted candidates for an optional AI rerank."""
        matches = self.find(text, limit=max(1, min(12, int(limit))))
        useful = tuple(item for item in matches if item.score >= 0.18)
        return useful

    def ai_candidate_payload(self, matches: tuple) -> tuple[dict, ...]:
        rows = []
        for index, match in enumerate(tuple(matches)[:12], 1):
            descriptor = self.catalog.descriptor_for(match.entry)
            rows.append({
                "index": index,
                "installed_name": match.entry.name,
                "canonical_name": descriptor.canonical_name or match.entry.name,
                "vendor": descriptor.vendor,
                "aliases": list(descriptor.aliases[:12]),
                "categories": list(descriptor.categories[:6]),
                "local_score": match.score,
            })
        return tuple(rows)

    def begin_ai_confirmation(self, text: str, matches: tuple,
                              selected_index: int) -> LaunchDecision:
        choices = tuple(matches)
        index = int(selected_index) - 1
        if index < 0 or index >= len(choices):
            return LaunchDecision(
                "not_found", "AI 未能对应到本机已安装的软件。",
                self.extract_query(text))
        selected = choices[index]
        query = self.extract_query(text)
        descriptor = self.catalog.descriptor_for(selected.entry)
        canonical = descriptor.canonical_name or selected.entry.name
        decision = self._begin_pending(
            (selected,), query, kind="ai", scope="", label=canonical)
        message = (
            f"AI 把“{query}”理解为“{canonical}”，本机对应"
            f"“{selected.entry.name}”。是否打开？")
        return LaunchDecision(
            "confirm", message, query, selected, decision.choices)

    def _matches_for_products(self, product_ids: tuple[str, ...]) -> tuple:
        wanted = set(product_ids)
        matches = {}
        source_priority = {
            "manual": 0, "start_menu": 1, "apps_folder": 2,
            "app_paths": 3, "system": 4,
        }
        grouped = {}
        for descriptor in self.catalog.descriptors:
            if descriptor.product_id not in wanted:
                continue
            edition, _version = _product_variant(descriptor)
            grouped.setdefault((descriptor.product_id, edition), []).append(descriptor)

        for (product_id, edition), descriptors in grouped.items():
            # A user binding is an explicit choice and wins over duplicate
            # registry/start-menu representations of the same product.
            manual = [item for item in descriptors if item.entry.source == "manual"]
            candidates = manual or descriptors
            versioned = [item for item in candidates if _product_variant(item)[1]]
            if versioned:
                # App Paths often contributes a generic Photoshop.exe beside a
                # versioned start-menu shortcut.  Keep only versioned entries;
                # truly different installed years remain separate choices.
                candidates = versioned
            product = PRODUCT_BY_ID.get(product_id)
            for descriptor in candidates:
                _variant_edition, version = _product_variant(descriptor)
                matched_name = (
                    product.canonical_name if product else descriptor.canonical_name)
                match = AppMatch(descriptor.entry, 1.0, matched_name)
                identity = (product_id, edition, version)
                rank = (
                    source_priority.get(descriptor.entry.source, 9),
                    len(descriptor.entry.name), descriptor.entry.name.casefold())
                current = matches.get(identity)
                if current is None or rank < current[0]:
                    matches[identity] = (rank, match)
        return tuple(item[1] for item in matches.values())

    def _matches_for_category(self, category_id: str, vendor: str = "") -> tuple:
        matches = {}
        vendor_key = normalize_app_name(vendor)
        source_priority = {
            "manual": 0, "start_menu": 1, "apps_folder": 2,
            "app_paths": 3, "system": 4,
        }
        for descriptor in self.catalog.descriptors:
            if category_id not in descriptor.categories:
                continue
            if vendor_key and vendor_key not in normalize_app_name(descriptor.vendor):
                continue
            category_count = max(1, len(descriptor.categories))
            score = 0.94 if category_count == 1 else 0.90
            match = AppMatch(
                descriptor.entry, score,
                descriptor.canonical_name or descriptor.entry.name)
            identity = ("product:" + descriptor.product_id if descriptor.product_id
                        else "target:" + _target_key(descriptor.entry.target))
            rank = (source_priority.get(descriptor.entry.source, 9),
                    len(descriptor.entry.name), descriptor.entry.name.casefold())
            current = matches.get(identity)
            if current is None or rank < current[0]:
                matches[identity] = (rank, match)
        ordered = [item[1] for item in matches.values()]
        ordered.sort(key=lambda item: (
            -item.score, len(item.entry.name), item.entry.name.casefold()))
        return tuple(ordered)

    def _preferred(self, scope: str, matches: tuple):
        target = self.catalog.preference(scope)
        if not target:
            return None
        wanted = _target_key(target)
        return next((item for item in matches
                     if _target_key(item.entry.target) == wanted), None)

    @staticmethod
    def _choice_labels(choices: tuple) -> str:
        return "\n".join(
            f"{index + 1}. {item.entry.name}"
            for index, item in enumerate(choices[:3]))

    def _begin_pending(self, matches: tuple, query: str, *, kind: str,
                       scope: str, label: str, sensitive: bool = False):
        choices = tuple(matches[:3])
        self._pending = choices
        self._pending_query = query
        self._pending_deadline = time.monotonic() + PENDING_SECONDS
        self._pending_context = {
            "kind": kind, "scope": scope, "label": label,
            "sensitive": bool(sensitive),
        }
        if sensitive and len(choices) == 1:
            message = (
                f"“{choices[0].entry.name}”属于系统管理工具，"
                "请说“确认打开”后再启动。")
        else:
            message = (
                f"请选择一个{label}（共{len(choices)}个）：\n"
                f"{self._choice_labels(choices)}\n"
                "请直接说“第一个”、软件全名或“取消”。")
        return LaunchDecision(
            "confirm", message, query, choices[0] if choices else None, choices)

    def _launch_with_receipt(self, match: AppMatch, prefix: str = "") -> LaunchDecision:
        decision = self._launch(match)
        if decision.status != "open" or not prefix:
            return decision
        return LaunchDecision(
            decision.status, prefix + decision.message,
            decision.query, match, decision.choices)

    def _unique_or_pending(self, matches: tuple, query: str, *, kind: str,
                           scope: str, label: str, execute: bool,
                           receipt_prefix: str = "") -> LaunchDecision:
        if not matches:
            return LaunchDecision(
                "not_found", f"电脑中没有找到已安装的“{label}”。", query)
        preferred = self._preferred(scope, matches)
        if preferred is not None:
            if self._sensitive(preferred.entry):
                return self._begin_pending(
                    (preferred,), query, kind=kind, scope=scope,
                    label=label, sensitive=True)
            if not execute:
                return LaunchDecision(
                    "open", f"将打开“{preferred.entry.name}”。",
                    query, preferred)
            return self._launch_with_receipt(preferred, receipt_prefix)
        if len(matches) == 1:
            best = matches[0]
            if self._sensitive(best.entry):
                return self._begin_pending(
                    matches, query, kind=kind, scope=scope,
                    label=label, sensitive=True)
            if not execute:
                return LaunchDecision(
                    "open", f"将打开“{best.entry.name}”。", query, best)
            return self._launch_with_receipt(best, receipt_prefix)
        return self._begin_pending(
            matches, query, kind=kind, scope=scope, label=label)

    def _expire_pending(self) -> None:
        if (self._pending_context and self._pending and
                time.monotonic() > self._pending_deadline):
            self._clear_pending()

    def _clear_pending(self) -> None:
        self._pending = ()
        self._pending_query = ""
        self._pending_context = None
        self._pending_deadline = 0.0

    def cancel_pending(self) -> bool:
        """Cancel a pending choice without launching anything."""
        had_pending = bool(self._pending)
        self._clear_pending()
        return had_pending

    def decide(self, text: str, execute: bool = True) -> LaunchDecision:
        self._expire_pending()
        resolution = resolve_query(text)
        query = resolution.normalized or self.extract_query(text)
        if resolution.kind == "product":
            matches = self._matches_for_products(resolution.product_ids)
            scope = "product:" + "+".join(resolution.product_ids)
            spoken = query.upper() if len(query) <= 4 and query.isascii() else query
            prefix = f"已识别“{spoken}”对应“{resolution.label}”；"
            return self._unique_or_pending(
                matches, query, kind="product", scope=scope,
                label=resolution.label, execute=execute,
                receipt_prefix=prefix)
        if resolution.kind == "category":
            matches = self._matches_for_category(
                resolution.category_id, resolution.vendor)
            scope = "category:" + resolution.category_id
            if resolution.vendor:
                scope += ":" + normalize_app_name(resolution.vendor)
            label = resolution.label
            if resolution.vendor:
                label = f"{resolution.vendor}的{label}"
            prefix = f"已找到唯一的{label}；"
            return self._unique_or_pending(
                matches, query, kind="category", scope=scope,
                label=label, execute=execute, receipt_prefix=prefix)
        self._pending_context = None
        self._pending_deadline = 0.0
        fuzzy_product = self._decide_fuzzy_product(query, execute)
        if fuzzy_product is not None:
            return fuzzy_product
        decision = super().decide(text, execute=execute)
        if decision.status == "not_found":
            suggestion = self._weak_local_suggestion(query)
            if suggestion is not None:
                return suggestion
        return decision

    @staticmethod
    def recognizes_capability_request(text: str) -> bool:
        resolution = resolve_query(text)
        if resolution.kind != "category":
            return False
        return bool(re.search(
            r"(?:我要|我想|帮我找|找个|找一个|用|打开|启动|运行|唤起)",
            str(text or "")))

    def can_handle_confirmation(self, text: str) -> bool:
        self._expire_pending()
        if not self._pending:
            return False
        source = str(text or "").strip()
        if re.search(r"(?:确认打开|取消|算了|都不是|换一个|下一个|"
                     r"第[一二三四五12345]个|[一二三123]号|默认|以后)", source):
            return True
        query = self.extract_query(source)
        if not query:
            return False
        scores = []
        for item in self._pending:
            descriptor = self.catalog.descriptor_for(item.entry)
            names = (item.entry.name, descriptor.canonical_name,
                     *descriptor.aliases)
            scores.append(max((self._score(query, name) for name in names if name),
                              default=0.0))
        return bool(scores and max(scores) >= 0.78)

    @staticmethod
    def _ordinal_index(text: str):
        mapping = {
            "第一个": 0, "第一": 0, "第1个": 0, "第1": 0,
            "一号": 0, "1号": 0,
            "第二个": 1, "第二": 1, "第2个": 1, "第2": 1,
            "二号": 1, "2号": 1,
            "第三个": 2, "第三": 2, "第3个": 2, "第3": 2,
            "三号": 2, "3号": 2,
        }
        for phrase, index in mapping.items():
            if phrase in text:
                return index
        return None

    def _named_index(self, text: str):
        raw_query = normalize_app_name(text)
        contained = []
        for index, item in enumerate(self._pending):
            descriptor = self.catalog.descriptor_for(item.entry)
            names = (item.entry.name, descriptor.canonical_name,
                     *descriptor.aliases)
            lengths = [
                len(token) for token in
                (normalize_app_name(name) for name in names if name)
                if len(token) >= 2 and token in raw_query
            ]
            if lengths:
                contained.append((max(lengths), index))
        contained.sort(reverse=True)
        if contained and (len(contained) == 1 or
                          contained[0][0] > contained[1][0]):
            return contained[0][1]

        query = self.extract_query(re.sub(
            r"(?:以后|默认|总是|就用|使用|选择|打开|启动|运行|确认)",
            "", text))
        if not query:
            return None
        scored = []
        for index, item in enumerate(self._pending):
            descriptor = self.catalog.descriptor_for(item.entry)
            names = (item.entry.name, descriptor.canonical_name,
                     *descriptor.aliases)
            score = max((self._score(query, name) for name in names if name),
                        default=0.0)
            scored.append((score, index))
        scored.sort(reverse=True)
        if not scored or scored[0][0] < 0.72:
            return None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.08:
            return None
        return scored[0][1]

    def _remove_choice(self, index: int) -> LaunchDecision:
        if index < 0 or index >= len(self._pending):
            return LaunchDecision(
                "confirm", "没有对应到要排除的候选项。",
                self._pending_query, choices=self._pending)
        remaining = tuple(item for position, item in enumerate(self._pending)
                          if position != index)
        self._pending = remaining
        self._pending_deadline = time.monotonic() + PENDING_SECONDS
        if not remaining:
            query = self._pending_query
            self._clear_pending()
            return LaunchDecision(
                "not_found", "候选项已经全部排除，本次不打开软件。", query)
        label = (self._pending_context or {}).get("label", "候选软件")
        return LaunchDecision(
            "confirm",
            f"已排除该项，剩余{len(remaining)}个{label}：\n"
            f"{self._choice_labels(remaining)}\n"
            "请继续说序号、软件全名或“取消”。",
            self._pending_query, remaining[0], remaining)

    def confirm(self, text: str) -> LaunchDecision:
        self._expire_pending()
        if not self._pending_context:
            return super().confirm(text)
        if not self._pending:
            return LaunchDecision("not_found", "候选已超时，请重新说要打开的软件。")
        source = str(text or "").strip()
        if any(phrase in source for phrase in ("取消", "算了", "都不是", "不用了")):
            query = self._pending_query
            self._clear_pending()
            return LaunchDecision("cancelled", "已取消，本次不打开软件。", query)

        index = self._ordinal_index(source)
        if any(phrase in source for phrase in ("换一个", "下一个")):
            return self._remove_choice(0)
        if any(phrase in source for phrase in ("不是", "不要", "排除")):
            return self._remove_choice(index if index is not None else 0)

        if "确认打开" in source or normalize_app_name(source) in {"确认", "确定", "打开"}:
            index = 0
        if index is None:
            index = self._named_index(source)
        if index is None or index >= len(self._pending):
            return LaunchDecision(
                "confirm", "没有对应到候选项，请说序号、软件全名或“取消”。",
                self._pending_query, choices=self._pending)

        selected = self._pending[index]
        query = self._pending_query
        context = dict(self._pending_context or {})
        make_default = any(word in source for word in ("以后", "默认", "总是"))
        self._clear_pending()
        if make_default and context.get("scope"):
            self.catalog.set_preference(context["scope"], selected.entry.target)
        if query and context.get("kind") in {"name", "fuzzy", "similar", "ai"}:
            self.catalog.remember_alias(query, selected.entry)
        decision = self._launch(selected)
        if decision.status != "open":
            return decision
        suffix = "，并已设为默认。" if make_default else "。"
        return LaunchDecision(
            "open", f"已选择“{selected.entry.name}”{suffix}",
            query, selected)
