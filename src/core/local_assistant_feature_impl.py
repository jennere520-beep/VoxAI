"""Final local-assistant facade with routines, interaction and hotspot tools."""
from __future__ import annotations

import re
import time
from difflib import SequenceMatcher
from datetime import date, datetime, time as clock_time, timedelta

try:
    from pypinyin import lazy_pinyin
except ImportError:  # Character similarity remains a safe offline fallback.
    lazy_pinyin = None

from core.local_assistant_public_impl import *  # noqa: F401,F403
from core.local_assistant_public_impl import TimerService
from core.local_assistant_impl import LocalCommandResult
from core.local_assistant_impl import LocalCommandRouter as _LocalCommandRouter
from core.companion_service import CompanionService, ReminderEvent, RoutineScheduler
from core.hotspot_service import HotspotService
from core.reminder_messages import schedule_completion_variants
from core.steward_dialogue import deletion_request, is_cancel, new_task, non_action
from core.file_search import ordinal
from core.schedule_service import (
    MemoService, ParsedSchedule, ScheduleParseError, ScheduleService,
    extract_schedule_title,
    format_schedule_time, looks_like_schedule, parse_schedule,
    parse_spoken_date, parse_spoken_time, resolve_due)


class LocalCommandRouter(_LocalCommandRouter):
    def __init__(self, config, timer_service, app_launcher=None,
                 companion=None, hotspot=None, activity_monitor=None):
        super().__init__(config, timer_service, app_launcher)
        state_dir = timer_service.db_path.parent
        self.companion = companion or CompanionService(config)
        self.routines = RoutineScheduler(
            config, state_dir / "assistant_state.db", activity_monitor=activity_monitor)
        self.routines.attach_companion(self.companion)
        self.hotspot = hotspot or HotspotService(state_dir / "hotspot_cache.json")
        self.schedules = ScheduleService(state_dir / "assistant_state.db")
        self.memos = MemoService(state_dir / "assistant_state.db")
        self._pending_schedule = None
        self._pending_schedule_delete = None
        self._pending_memo = None

    def has_pending_schedule(self) -> bool:
        pending = self._pending_schedule
        if not pending:
            return False
        if time.monotonic() > float(pending.get("expires_at", 0)):
            # Expiry is a safe fallback, never a destructive cancellation.
            self.finish_pending_followup_timeout()
            return False
        return True

    def cancel_pending_schedule(self) -> bool:
        existed = bool(
            self._pending_schedule or self._pending_schedule_delete or self._pending_memo)
        self._pending_schedule = None
        self._pending_schedule_delete = None
        self._pending_memo = None
        return existed

    def has_pending_schedule_followup(self) -> bool:
        pending = (
            self._pending_schedule or self._pending_schedule_delete or self._pending_memo)
        if not pending:
            return False
        if time.monotonic() > float(pending.get("expires_at", 0)):
            self.finish_pending_followup_timeout()
            return False
        return True

    def pending_schedule_delete_choices(self) -> tuple:
        if not self.has_pending_schedule_followup() or not self._pending_schedule_delete:
            return ()
        return tuple(self._pending_schedule_delete.get("choices", ()))

    def pending_followup_kind(self) -> str:
        if self._pending_schedule_delete:
            return "delete"
        if self._pending_memo:
            return str(self._pending_memo.get("stage") or "memo_group")
        if self._pending_schedule:
            return "schedule_time"
        return ""

    def finish_pending_followup_timeout(self) -> str:
        if self._pending_schedule:
            parsed = self._pending_schedule["parsed"]
            record = self.memos.add(parsed.title, "备忘")
            self._pending_schedule = None
            return f"未听到具体时间，已将“{record.content}”保存为无日期备忘。"
        if self._pending_memo:
            item = self._pending_memo
            record = self.memos.add(
                item["content"], item.get("default_group", "备忘"))
            self._pending_memo = None
            if item.get("stage") in {"memo_group_create", "memo_group_similar"}:
                return (f"未听到分组选择，没有新建分组；已将内容保存到"
                        f"“{record.group_name}”分组。")
            return f"未听到分组，已将内容保存到“{record.group_name}”分组。"
        if self._pending_schedule_delete:
            self._pending_schedule_delete = None
            return "未听到要删除哪一条，本次没有删除任何日程。"
        return "补充信息监听已结束。"

    @staticmethod
    def _group_from_text(text: str) -> str:
        source = str(text or "").strip()
        match = re.search(
            r"(?:记录到|记到|放到|添加到|存到|归到|移到|选择|新建|创建|添加|删除)"
            r"(?P<group>[A-Za-z0-9_\-\u4e00-\u9fff]{1,24})分组", source)
        if not match:
            match = re.fullmatch(
                r"\s*(?P<group>[A-Za-z0-9_\-\u4e00-\u9fff]{1,24})分组\s*[。！!]?",
                source)
        group = str(match.group("group") if match else "").strip()
        # Natural Chinese commonly says “放到日常的分组”; the final 的 is a
        # connector, not part of the requested group name.
        if len(group) > 1 and group.endswith("的"):
            group = group[:-1].rstrip()
        return group

    @staticmethod
    def _memo_content(text: str, group: str = "") -> str:
        source = str(text or "").strip()
        instruction = re.search(
            r"(?:[；;，,。]\s*)?(?:然后)?(?:将|把)?(?:这个|这条|上面的内容)?"
            r"(?:记录到|记到|放到|添加到|存到|归到)"
            r"[A-Za-z0-9_\-\u4e00-\u9fff]{1,24}分组", source)
        if instruction:
            content = source[:instruction.start()]
        else:
            content = source
            if group:
                content = re.sub(
                    rf"(?:记录到|记到|放到|添加到|存到|归到){re.escape(group)}分组",
                    " ", content)
        content = re.sub(
            r"^(?:请|麻烦)?(?:帮我)?(?:记录一下|记一下|记个备忘|添加备忘|新建备忘|"
            r"我最近有个很好的(?:idea|想法)(?:就是)?|我有个(?:idea|想法)(?:就是)?)",
            "", content, flags=re.IGNORECASE)
        content = re.sub(r"^(?:把|将|这个|这条)+", "", content.strip())
        content = re.sub(r"[；;，,。\s]+$", "", content.strip())
        return content[:1000]

    @staticmethod
    def _group_similarity(left: str, right: str) -> float:
        first = MemoService.normalize_group(left).casefold()
        second = MemoService.normalize_group(right).casefold()
        if not first or not second or min(len(first), len(second)) < 2:
            return 0.0
        character_score = SequenceMatcher(None, first, second).ratio()
        if lazy_pinyin is None:
            return character_score
        try:
            first_pinyin = "".join(lazy_pinyin(first))
            second_pinyin = "".join(lazy_pinyin(second))
            pinyin_score = SequenceMatcher(
                None, first_pinyin, second_pinyin).ratio()
        except (TypeError, ValueError):
            pinyin_score = 0.0
        return max(character_score, pinyin_score)

    def _similar_memo_group(self, requested: str) -> str:
        scored = sorted(
            ((self._group_similarity(requested, existing), existing)
             for existing in self.memos.groups(include_schedule=False)
             if existing.casefold() != requested.casefold()),
            reverse=True)
        if not scored or scored[0][0] < 0.86:
            return ""
        if len(scored) > 1 and scored[0][0] < 0.999 and scored[0][0] - scored[1][0] < 0.12:
            return ""
        return scored[0][1]

    def pending_memo_group_context(self) -> dict:
        """Return only labels needed for safe confirmation bubble buttons."""
        if not self.has_pending_schedule_followup() or not self._pending_memo:
            return {}
        item = self._pending_memo
        return {
            "stage": str(item.get("stage") or "memo_group"),
            "requested_group": str(item.get("requested_group") or ""),
            "similar_group": str(item.get("similar_group") or ""),
            "default_group": str(item.get("default_group") or "备忘"),
        }

    def _save_pending_memo(self, group: str, prefix: str = "已") -> LocalCommandResult:
        item = self._pending_memo
        if not item:
            return LocalCommandResult(True, "当前没有等待保存的备忘。", "memo_invalid")
        self._pending_memo = None
        record = self.memos.add(item["content"], group)
        return LocalCommandResult(
            True, f"{prefix}将内容保存到“{record.group_name}”分组。",
            "memo_created", payload=record)

    def _begin_memo_group_confirmation(
            self, content: str, requested_group: str,
            default_group: str = "备忘") -> LocalCommandResult:
        requested = self.memos.normalize_group(requested_group)
        existing_groups = self.memos.groups(include_schedule=False)
        exact = next(
            (name for name in existing_groups
             if name.casefold() == requested.casefold()), "")
        if exact:
            self._pending_memo = {
                "content": content, "default_group": default_group}
            return self._save_pending_memo(exact)
        if not requested or requested == self.memos.RESERVED_GROUP:
            self._pending_memo = {
                "content": content, "default_group": default_group}
            return self._save_pending_memo(
                default_group, "该名称不能作为备忘分组，已")

        similar = self._similar_memo_group(requested)
        stage = "memo_group_similar" if similar else "memo_group_create"
        self._pending_memo = {
            "stage": stage,
            "content": content,
            "requested_group": requested,
            "similar_group": similar,
            "default_group": default_group,
            "expires_at": time.monotonic() + 120.0,
        }
        if similar:
            message = (
                f"当前没有“{requested}”分组，但发现相似的“{similar}”分组。"
                f"请选择使用“{similar}”、新建“{requested}”，或保存到“{default_group}”。"
                "现在会自动继续听。")
        else:
            message = (
                f"当前没有“{requested}”分组，是否新建？"
                f"说“是”会新建并保存；说“否”会保存到“{default_group}”。"
                "现在会自动继续听。")
        return LocalCommandResult(True, message, stage, payload=self._pending_memo)

    @staticmethod
    def _group_confirmation_intent(source: str, stage: str) -> str:
        compact = re.sub(r"[\s，,。！？!?]+", "", str(source or "").casefold())
        if any(word in compact for word in ("保存到备忘", "默认分组", "不要新建", "不创建")):
            return "default"
        if compact in {"否", "不用", "不要", "不", "算了"}:
            return "default"
        if stage == "memo_group_similar":
            if any(word in compact for word in ("使用现有", "用现有", "相似分组", "就用这个")):
                return "similar"
            if compact in {"是", "好的", "可以", "确认", "确定"}:
                return "similar"
        if any(word in compact for word in ("新建", "创建", "增加分组", "添加分组")):
            return "create"
        if stage == "memo_group_create" and compact in {
                "是", "好的", "可以", "确认", "确定", "增加", "添加"}:
            return "create"
        return ""

    def _route_memo(self, text: str) -> LocalCommandResult:
        source = str(text or "").strip()
        if self._pending_memo:
            pending_stage = str(self._pending_memo.get("stage") or "memo_group")
            if (source in {"取消", "取消本次", "不用了", "停止"}
                    or (pending_stage == "memo_group" and source == "算了")):
                self.cancel_pending_schedule()
                return LocalCommandResult(True, "已取消，本次没有保存备忘。",
                                          "memo_cancelled")
            item = self._pending_memo
            stage = pending_stage
            if stage in {"memo_group_create", "memo_group_similar"}:
                intent = self._group_confirmation_intent(source, stage)
                if intent == "default":
                    return self._save_pending_memo(
                        item.get("default_group", "备忘"), "没有新建分组，已")
                if intent == "similar" and item.get("similar_group"):
                    return self._save_pending_memo(
                        item["similar_group"], "已使用现有分组并")
                if intent == "create":
                    requested = item["requested_group"]
                    self.memos.add_group(requested)
                    return self._save_pending_memo(requested, "已新建分组并")
                return LocalCommandResult(
                    True,
                    (f"请说“使用{item['similar_group']}分组”、"
                     f"“新建{item['requested_group']}分组”或"
                     f"“保存到{item.get('default_group', '备忘')}”。"
                     if stage == "memo_group_similar" else
                     f"请回答是否新建“{item['requested_group']}”分组，"
                     f"也可以说“保存到{item.get('default_group', '备忘')}”。"),
                    stage, payload=item)
            group = self._group_from_text(source)
            if not group:
                return LocalCommandResult(
                    True, "还没有听到分组名称，请直接说“创意分组”或“工作分组”。",
                    "memo_need_group", payload=self._pending_memo)
            return self._begin_memo_group_confirmation(
                item["content"], group, item.get("default_group", "备忘"))

        create_group = re.search(
            r"(?:新建|创建|添加)(?P<group>[A-Za-z0-9_\-\u4e00-\u9fff]{1,24})分组",
            source)
        if create_group and not any(word in source for word in ("记录到", "放到", "存到")):
            created, name = self.memos.add_group(create_group.group("group"))
            return LocalCommandResult(
                True, f"已创建“{name}”分组。" if created else f"“{name}”分组已经存在。",
                "memo_group_created" if created else "memo_group_exists")
        delete_group = re.fullmatch(
            r"(?:删除|移除)(?P<group>[A-Za-z0-9_\-\u4e00-\u9fff]{1,24})分组[。！!]?",
            source)
        if delete_group:
            name = delete_group.group("group")
            revision = self.memos.group_revision(name)
            if revision is None:
                return LocalCommandResult(True, "没有找到可删除的分组。", "memo_group_not_found")
            return LocalCommandResult(True, f"确认删除分组「{name}」？分组内的备忘会移到默认分组，不会丢失。",
                                      "memo_delete_preview", payload=("group", name, revision))
        if any(phrase in source for phrase in (
                "查看分组", "有哪些分组", "备忘分组", "分组列表")):
            return LocalCommandResult(
                True, "当前分组：" + "、".join(self.memos.groups()) + "。",
                "memo_group_list", payload=self.memos.groups())
        if any(phrase in source for phrase in (
                "查看备忘", "备忘录内容", "我的备忘", "有哪些备忘")):
            records = self.memos.items(limit=20)
            if not records:
                return LocalCommandResult(True, "当前没有无日期备忘。", "memo_list")
            summary = "；".join(
                f"[{record.group_name}] {record.content}" for record in records[:10])
            return LocalCommandResult(True, "备忘录：" + summary + "。",
                                      "memo_list", payload=records)
        if deletion_request(source) == "memo":
            candidate = re.fullmatch(r"(?:删除|移除)(?:(.{1,24}?)分组(?:里面|里的|中|里))?(?:备忘录?[:：]?)?[「《“\"]?(.+?)[」》”\"]?(?:备忘录?|这条备忘)?", source)
            if candidate:
                group, clue = candidate.groups()
                matched = [item for item in self.memos.items(group or "", limit=201) if item.content == clue]
                if len(matched) == 1:
                    record = matched[0]
                    return LocalCommandResult(True, f"确认删除「{record.group_name}」中的备忘「{record.content}」？",
                                              "memo_delete_preview", payload=("memo", record))
            return LocalCommandResult(True, "请在备忘与日程中核对具体条目后删除。本次没有更改。", "memo_delete_review")

        group = self._group_from_text(source)
        idea_intent = bool(re.search(
            r"(?:我最近)?有个(?:很好的)?(?:idea|想法)|我想到一个|记个想法",
            source, flags=re.IGNORECASE))
        memo_intent = idea_intent or any(phrase in source for phrase in (
            "记录一下", "帮我记一下", "记个备忘", "添加备忘", "新建备忘",
            "记录到", "记到", "放到", "添加到", "存到"))
        if not memo_intent:
            return LocalCommandResult(False)
        content = self._memo_content(source, group)
        if not content:
            return LocalCommandResult(True, "请告诉我要记录的具体内容。", "memo_invalid")
        if group:
            return self._begin_memo_group_confirmation(content, group, "备忘")
        if idea_intent:
            self._pending_memo = {
                "content": content, "default_group": "备忘",
                "expires_at": time.monotonic() + 120.0}
            return LocalCommandResult(
                True, "这个想法记下啦，要放到哪个分组？请直接说“创意分组”等名称，"
                      "现在会自动继续听。",
                "memo_need_group", payload=self._pending_memo)
        record = self.memos.add(content, "备忘")
        return LocalCommandResult(
            True, f"已将“{record.content}”保存到“备忘”分组。",
            "memo_created", payload=record)

    def add_text_record(self, text: str, group: str = "备忘",
                        selected_date: date | None = None,
                        selected_time: clock_time | None = None,
                        now: datetime | None = None) -> LocalCommandResult:
        """Create a memo or schedule from the manager's unified text editor."""
        source = str(text or "").strip()
        current = now or datetime.now()
        if not source:
            return LocalCommandResult(True, "请输入备忘或日程内容。", "memo_invalid")
        try:
            parsed = parse_schedule(source, current)
        except ScheduleParseError as exc:
            return LocalCommandResult(True, str(exc), "schedule_invalid")
        explicit_memo = bool(re.search(
            r"备忘|记录一下|帮我记一下|记个|(?:idea|想法)|"
            r"记录到|记到|放到|添加到|存到|归到",
            source, flags=re.IGNORECASE))
        has_temporal_context = bool(
            selected_date is not None or selected_time is not None
            or parsed.date_kind != "none" or parsed.target_time is not None)
        is_schedule = bool(
            has_temporal_context
            or (looks_like_schedule(source) and not explicit_memo))
        if is_schedule:
            target_date = selected_date or parsed.target_date
            date_kind = "calendar" if selected_date is not None else parsed.date_kind
            target_time = selected_time or parsed.target_time
            inferred = parsed.time_inferred
            if selected_date is not None and target_time is None:
                target_time = clock_time(8, 0)
                inferred = True
            if target_time is None:
                return LocalCommandResult(
                    True, "没有找到提醒时间；请在上方选择日期/时间，或在文字中写明上午、下午、晚上或具体钟点。",
                    "schedule_need_time", payload=parsed)
            manual = ParsedSchedule(
                parsed.title, target_date, target_time, date_kind,
                source, inferred)
            if not manual.title:
                return LocalCommandResult(
                    True, "请输入要提醒的具体事项。", "schedule_invalid")
            return self._save_schedule(manual, current)

        embedded_group = self._group_from_text(source)
        destination = embedded_group or str(group or "备忘").strip() or "备忘"
        content = self._memo_content(source, embedded_group)
        if not content:
            return LocalCommandResult(True, "请输入备忘内容。", "memo_invalid")
        created, _name = self.memos.add_group(destination)
        record = self.memos.add(content, destination)
        prefix = "已新建分组并" if created else "已"
        return LocalCommandResult(
            True, f"{prefix}将内容保存到“{record.group_name}”分组。",
            "memo_created", payload=record)

    @staticmethod
    def _schedule_prompt(parsed: ParsedSchedule) -> str:
        day = parsed.target_date
        if parsed.date_kind == "none":
            date_text = "最近的合适日期"
        else:
            date_text = f"{day.month}月{day.day}日"
        return (
            f"已记下“{parsed.title}”，日期按{date_text}处理；还需要几点提醒？"
            "请直接说“下午五点”或“晚上八点半”，现在会自动继续听。")

    def _save_schedule(self, parsed: ParsedSchedule,
                       current: datetime) -> LocalCommandResult:
        try:
            due = resolve_due(parsed, current)
        except ScheduleParseError as exc:
            self._pending_schedule = {
                "parsed": ParsedSchedule(
                    parsed.title, parsed.target_date, None,
                    parsed.date_kind, parsed.source_text),
                "expires_at": time.monotonic() + 120.0,
            }
            return LocalCommandResult(
                True, f"{exc} 请直接说一个未来时间，现在会自动继续听。",
                "schedule_need_time", payload=self._pending_schedule["parsed"])
        record = self.schedules.create(parsed.title, due, parsed.source_text)
        self._pending_schedule = None
        return LocalCommandResult(
            True,
            f"已添加日程：{format_schedule_time(due, current)}提醒“{record.title}”。",
            "schedule_created", payload=record)

    def _schedule_delete_result(self, choices, current: datetime) -> LocalCommandResult:
        records = tuple(choices or ())
        if not records:
            return LocalCommandResult(
                True, "没有找到匹配的待办日程。", "schedule_not_found")
        if len(records) == 1:
            record = records[0]
            return LocalCommandResult(
                True,
                f"确认取消日程：{format_schedule_time(record.due_datetime, current)}「{record.title}」？确认前不会更改。",
                "schedule_cancel_preview", payload=records)
        self._pending_schedule_delete = {
            "choices": records[:8], "expires_at": time.monotonic() + 120.0}
        lines = ["同一时间找到多条日程，请说序号或事项名称："]
        for index, record in enumerate(records[:8], 1):
            lines.append(
                f"{index}. {format_schedule_time(record.due_datetime, current)} {record.title}")
        lines.append("现在会自动继续听，15秒无输入则不删除。")
        return LocalCommandResult(
            True, "\n".join(lines), "schedule_delete_confirm",
            payload=records[:8])

    def _choose_pending_schedule_delete(self, source: str,
                                        current: datetime) -> LocalCommandResult:
        records = self.pending_schedule_delete_choices()
        if not records:
            return LocalCommandResult(False)
        if source in {"取消", "不用了", "算了", "停止"}:
            self._pending_schedule_delete = None
            return LocalCommandResult(
                True, "已取消，本次没有删除任何日程。", "schedule_cancelled")
        if non_action(source):
            self._pending_schedule_delete = None
            return LocalCommandResult(True, "未取消任何日程。", "schedule_cancelled")
        index = ordinal(source)
        matches = []
        if index is not None and 0 <= index < len(records):
            matches = [records[index]]
        else:
            matches = [record for record in records if record.title == source.strip('「」《》“”')]
        if len(matches) != 1:
            return LocalCommandResult(
                True, "没有听清要删除哪一条，请说“第一个”或直接说事项名称。",
                "schedule_delete_confirm", payload=records)
        self._pending_schedule_delete = None
        return self._schedule_delete_result(matches, current)

    def _find_schedules_to_delete(self, source: str,
                                  current: datetime) -> tuple:
        try:
            target_date, date_kind = parse_spoken_date(source, current)
            target_time = parse_spoken_time(source)
        except ScheduleParseError:
            return ()
        target = extract_schedule_title(source)
        target = re.sub(
            r"取消|删除|移除|全部|待办|历史|这条|那个|关于|的", " ", target)
        target = re.sub(r"\s+", " ", target).strip()
        if date_kind != "none" or target_time is not None:
            day = target_date if date_kind != "none" else current.date()
            if target_time is not None:
                start = datetime.combine(day, target_time)
                end = start.replace(second=0, microsecond=0) + timedelta(minutes=1)
            else:
                start = datetime.combine(day, datetime.min.time())
                end = start + timedelta(days=1)
            return self.schedules.find(start, end, target, 20)
        records = self.schedules.active(100)
        if target:
            records = tuple(record for record in records if target in record.title)
        return records

    def _route_schedule(self, text: str,
                        now: datetime | None = None) -> LocalCommandResult:
        source = str(text or "").strip()
        current = now or datetime.now()

        if non_action(source) and not is_cancel(source):
            self._pending_schedule_delete = None
            return LocalCommandResult(False)
        if self._pending_schedule_delete and new_task(source):
            self._pending_schedule_delete = None
        if self._pending_schedule_delete:
            return self._choose_pending_schedule_delete(source, current)

        if re.fullmatch(r"(?:请|帮我|麻烦|我要|我想|\s)*(?:(?:取消|删除)(?:全部|所有)日程|清空日程)", source):
            self.cancel_pending_schedule()
            records = self.schedules.active(1001)
            if not records or len(records) > 1000:
                return LocalCommandResult(True, "没有待办日程，或条目过多，请在日程界面核对。", "schedule_not_found")
            return LocalCommandResult(
                True, f"确认取消当前这 {len(records)} 条待办日程？之后新增的日程不在此次范围内。",
                "schedule_cancel_preview", payload=records)
        if deletion_request(source) == "schedule":
            self._pending_schedule = None
            return self._schedule_delete_result(
                self._find_schedules_to_delete(source, current), current)
        if any(phrase in source for phrase in (
                "查看日程", "日程列表", "有什么日程", "有哪些日程", "我的日程")):
            day = re.search(r"今天|明天|后天", source)
            if day:
                start = datetime.combine(current.date() + timedelta(days={"今天":0,"明天":1,"后天":2}[day[0]]), clock_time.min)
                items = self.schedules.find(start, start + timedelta(days=1), limit=10)
            else:
                items = self.schedules.active(10)
            if not items:
                return LocalCommandResult(True, "当前没有待办日程。", "schedule_list")
            summary = "；".join(
                f"{format_schedule_time(item.due_datetime, current)} {item.title}"
                for item in items)
            return LocalCommandResult(True, "待办日程：" + summary + "。", "schedule_list",
                                      payload=items)

        if self.has_pending_schedule():
            if source in {"取消", "不用了", "算了", "停止"}:
                self.cancel_pending_schedule()
                return LocalCommandResult(True, "已取消，本次没有创建日程。",
                                          "schedule_cancelled")
            pending = self._pending_schedule["parsed"]
            try:
                parsed_followup = parse_schedule(source, current, title=pending.title)
                if parsed_followup.target_time is None:
                    return LocalCommandResult(
                        True, "还没有听到具体时间，请直接说“下午五点”或“晚上八点半”。",
                        "schedule_need_time", payload=pending)
                target_date, date_kind = (
                    (parsed_followup.target_date, parsed_followup.date_kind)
                    if parsed_followup.date_kind != "none"
                    else (pending.target_date, pending.date_kind))
                combined = ParsedSchedule(
                    pending.title, target_date, parsed_followup.target_time, date_kind,
                    (pending.source_text + " / " + source)[:300],
                    parsed_followup.time_inferred)
                return self._save_schedule(combined, current)
            except ScheduleParseError as exc:
                return LocalCommandResult(
                    True, f"{exc} 请再说一次具体时间。",
                    "schedule_need_time", payload=pending)

        if not looks_like_schedule(source):
            return LocalCommandResult(False)
        try:
            parsed = parse_schedule(source, current)
        except ScheduleParseError as exc:
            return LocalCommandResult(True, str(exc), "schedule_invalid")
        if not parsed.title:
            return LocalCommandResult(
                True, "请告诉我要记录什么事情，例如“下午五点提醒我买菜”。",
                "schedule_invalid")
        if parsed.needs_time:
            self._pending_schedule = {
                "parsed": parsed, "expires_at": time.monotonic() + 120.0}
            return LocalCommandResult(
                True, self._schedule_prompt(parsed), "schedule_need_time", payload=parsed)
        return self._save_schedule(parsed, current)

    def set_runtime_location(self, label: str, presence: str = "unknown") -> None:
        self.companion.set_runtime_location(label, presence)

    def route(self, text: str) -> LocalCommandResult:
        source = str(text or "").strip()
        if not self.config.get("local_commands_enabled", True) or (non_action(source) and not is_cancel(source)):
            return LocalCommandResult(False)
        if new_task(source) and not is_cancel(source) and self.has_pending_schedule_followup():
            self.finish_pending_followup_timeout()
        memo = self._route_memo(source)
        if memo.handled:
            return memo
        scheduled = self._route_schedule(source)
        if scheduled.handled:
            return scheduled
        base = super().route(text)
        if base.handled:
            return base
        if not self.config.get("local_commands_enabled", True):
            return base

        if any(phrase in source for phrase in ("离线能做什么", "离线功能", "本地指令帮助")):
            return LocalCommandResult(
                True,
                "离线状态仍可使用：语音输入、本地纠错、快捷资料、专注和倒计时、作息提醒、萌宠互动，以及打开本机软件；天气和热点需要网络，但热点可显示最近缓存。",
                "offline_help")

        if any(phrase in source for phrase in (
                "关闭自动问候", "取消自动问候", "不要自动问候")):
            self.config.set("automatic_greetings_enabled", False)
            return LocalCommandResult(
                True, "已关闭自动问候；六项作息时间和单项选择会保留，休息、天气与热点开关不受影响。",
                "greetings_disable")
        if any(phrase in source for phrase in (
                "开启自动问候", "打开自动问候", "恢复自动问候")):
            self.config.set("automatic_greetings_enabled", True)
            return LocalCommandResult(
                True, "已开启自动问候，将按已启用的上班、吃饭、午睡、下班和睡觉时间问候。",
                "greetings_enable")

        configured = self.companion.configure_from_text(source)
        if configured:
            return LocalCommandResult(True, configured, "routine_config")
        if any(phrase in source for phrase in ("查看作息", "作息提醒", "我的作息", "几点下班")):
            return LocalCommandResult(
                True, self.companion.describe_routines(), "routine_list")

        interaction = self.companion.interact(source)
        if interaction:
            return LocalCommandResult(True, interaction, "companion_interact")

        if any(phrase in source for phrase in ("关闭热点提示", "取消热点提示")):
            self.config.set("hotspot_digest_enabled", False)
            return LocalCommandResult(True, "已关闭每日热点提示；仍可随时问我“今日热点”。",
                                      "hotspot_disable")
        if any(phrase in source for phrase in ("开启热点提示", "打开热点提示")):
            self.config.set("hotspot_digest_enabled", True)
            return LocalCommandResult(True, "已开启每日热点提示。可在总设置的“宠物助手”中修改提示时间。",
                                      "hotspot_enable")
        if re.search(r"(?:今日|今天|当前|最近)?(?:热点|热搜|新闻)(?:是什么|有哪些|摘要|播报)?", source):
            result = self.hotspot.fetch(source)
            return LocalCommandResult(True, result.text,
                                      "hotspot_result" if result.ok else "hotspot_failed",
                                      payload=result)
        return base

    def collect_due(self, now=None) -> tuple:
        current = now or datetime.now()
        events = list(self.routines.due(current))
        timestamp = current.timestamp() if callable(getattr(current, "timestamp", None)) else None
        mode = str(self.config.get("companion_mode", "normal") or "normal")
        for schedule in (() if timestamp is None else self.schedules.collect_due(timestamp)):
            choices = schedule_completion_variants(schedule.title, mode)
            message = self.routines._choose_message_variant(
                f"{mode}|schedule|completion", choices)
            events.append(ReminderEvent(
                f"schedule-{schedule.schedule_id}", "schedule",
                schedule.title, message))
        if (not self.config.get("hotspot_digest_enabled", False)
                or not self.routines.proactive_allowed()):
            return tuple(events)
        clock = str(self.config.get("hotspot_digest_time", "09:30") or "09:30")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
            clock = "09:30"
        hour, minute = map(int, clock.split(":"))
        scheduled = hour * 60 + minute
        current_minute = current.hour * 60 + current.minute
        if scheduled <= current_minute <= scheduled + 10:
            day = current.date().isoformat()
            if self.routines._mark_daily_once("hotspot_digest", day, current.timestamp()):
                events.append(ReminderEvent(
                    f"hotspot-{day}", "hotspot", "热点提示", "正在获取今日热点…"))
        return tuple(events)
