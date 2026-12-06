"""Correction rule manager for scene-isolated local memory."""
from __future__ import annotations

from datetime import datetime
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from core.correction_memory import CorrectionMemoryStore
from ui import theme
from utils.monitors import center_child
from utils.i18n import bilingual as bi


def _l(zh: str, en: str) -> str:
    return bi(zh, en)


class CorrectionManagerWindow:
    def __init__(self, parent, store: CorrectionMemoryStore, current_scene: str,
                 on_close=None, last_trace=None):
        self.store = store
        self.current_scene = current_scene or "通用"
        self.on_close = on_close
        self.last_trace = last_trace
        self.window = ctk.CTkToplevel(parent)
        self.window.title(_l("纠错记忆", "Correction Memory"))
        self.window.geometry("820x620")
        self.window.transient(parent)
        theme.restyle(self.window)
        self.window.protocol("WM_DELETE_WINDOW", self._close)

        header = ctk.CTkFrame(self.window, fg_color="transparent")
        header.pack(fill=tk.X, padx=16, pady=(14, 8))
        ctk.CTkLabel(header, text=_l("查看范围", "Scope")).pack(side=tk.LEFT)
        self._scope_current = (_l("当前场景：", "Current mode: ")
                               + self.current_scene)
        self._scope_global = _l("公共库", "Shared rules")
        self._scope_all = _l("全部规则", "All rules")
        self.scope = ctk.CTkOptionMenu(
            header, values=[self._scope_current, self._scope_global, self._scope_all],
            command=lambda _=None: self._reload())
        self.scope.pack(side=tk.LEFT, padx=8)
        self.search = ctk.CTkEntry(header, placeholder_text=_l("搜索错误词或正确词", "Search incorrect or corrected text"), width=230)
        self.search.pack(side=tk.LEFT, padx=8)
        self.search.bind("<KeyRelease>", lambda _e: self._reload())
        ctk.CTkButton(header, text=_l("新增", "Add"), width=72, command=self._add).pack(side=tk.RIGHT)
        ctk.CTkButton(header, text=_l("撤销最近学习", "Undo last learning"), width=110,
                      command=self._undo).pack(side=tk.RIGHT, padx=5)

        ctk.CTkLabel(self.window,
                     text=_l("当前场景规则优先于公共库；短词默认要求相似上下文，避免误替换。", "Mode-specific rules take priority over shared rules. Short terms require similar context by default."),
                     text_color=theme.current("TEXT_MUTED")).pack(anchor="w", padx=18)
        if last_trace and last_trace.correction_result and last_trace.correction_result.replacements:
            recent = "、".join(
                f"{item.wrong}→{item.corrected}"
                for item in last_trace.correction_result.replacements[:4])
            ctk.CTkLabel(self.window, text=_l("最近一次自动修正：", "Most recent automatic correction: ") + recent,
                         text_color=theme.current("SUCCESS")).pack(
                anchor="w", padx=18, pady=(4, 0))
        self.body = ctk.CTkScrollableFrame(self.window)
        self.body.pack(fill=tk.BOTH, expand=True, padx=16, pady=10)
        self._reload()
        center_child(self.window, parent, 820, 620)

    def _selected_rules(self):
        value = self.scope.get()
        if value == self._scope_global:
            return [r for r in self.store.list_rules() if r.scope == "global"]
        if value == self._scope_all:
            return self.store.list_rules()
        return self.store.rules_for(self.current_scene)

    def _reload(self):
        for child in self.body.winfo_children():
            child.destroy()
        query = self.search.get().strip().casefold() if hasattr(self, "search") else ""
        rules = [r for r in self._selected_rules()
                 if not query or query in r.wrong.casefold() or query in r.corrected.casefold()]
        # 多义冲突提示：同一错误词存在多个正确写法时，替换按上下文消歧、分歧大则不替换
        from core.correction_memory import normalize_fragment
        groups = {}
        for r in rules:
            groups.setdefault(normalize_fragment(r.wrong), set()).add(r.corrected)
        conflict_keys = {k for k, v in groups.items() if len(v) > 1}
        if not rules:
            ctk.CTkLabel(self.body, text=_l("暂无纠错规则。识别后点击“修改并学习”即可添加。", "No correction rules yet. Use Apply and learn after recognition to add one."),
                         text_color=theme.current("TEXT_MUTED")).pack(pady=30)
            return
        if conflict_keys:
            ctk.CTkLabel(
                self.body,
                text=_l("注意：标记「多义」的词存在多个正确写法，替换时按上下文消歧，分歧大则不替换。", "Note: Ambiguous terms have multiple corrections. Context is used; unresolved matches are not replaced."),
                text_color=theme.current("WARNING")).pack(anchor="w", padx=6, pady=(2, 4))
        for rule in rules:
            row = ctk.CTkFrame(self.body)
            row.pack(fill=tk.X, padx=4, pady=4)
            scope = _l("公共", "Shared") if rule.scope == "global" else rule.scene
            mode = (_l("任意位置", "Anywhere") if rule.match_mode == "anywhere"
                    else _l("相似上下文", "Similar context"))
            last = (datetime.fromtimestamp(rule.last_hit_at).strftime("%m-%d %H:%M")
                    if rule.last_hit_at else _l("从未", "Never"))
            conflict_tag = _l(" · 多义⚠", " · Ambiguous⚠") if normalize_fragment(rule.wrong) in conflict_keys else ""
            text = (f"{rule.wrong}  →  {rule.corrected}{conflict_tag}\n{scope} · {mode} · "
                    f"{_l('命中', 'Hits')} {rule.hit_count} · {_l('确认', 'Confirmed')} {rule.confirm_count} · {_l('最近', 'Last')} {last}")
            ctk.CTkLabel(row, text=text, justify="left", anchor="w").pack(
                side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=7)
            ctk.CTkButton(row, text=_l("启用", "Enable") if not rule.enabled else _l("停用", "Disable"), width=58,
                          command=lambda r=rule: self._toggle(r)).pack(side=tk.RIGHT, padx=3)
            if rule.scope != "global":
                ctk.CTkButton(row, text=_l("公共", "Share"), width=58,
                              command=lambda r=rule: self._promote(r)).pack(side=tk.RIGHT, padx=3)
            ctk.CTkButton(row, text=_l("编辑", "Edit"), width=48,
                          command=lambda r=rule: self._edit(r)).pack(side=tk.RIGHT, padx=3)
            ctk.CTkButton(row, text=_l("范围", "Scope"), width=48,
                          command=lambda r=rule: self._switch_match(r)).pack(side=tk.RIGHT, padx=3)
            ctk.CTkButton(row, text=_l("删除", "Delete"), width=58, fg_color=theme.current("DANGER"),
                          command=lambda r=rule: self._delete(r)).pack(side=tk.RIGHT, padx=3)

    def _add(self):
        wrong = (ctk.CTkInputDialog(text=_l("错误词或短语", "Incorrect word or phrase"), title=_l("新增纠错", "Add correction")).get_input() or "").strip()
        if not wrong:
            return
        corrected = (ctk.CTkInputDialog(text=_l(f"“{wrong}”应改为", f"Replace '{wrong}' with"), title=_l("新增纠错", "Add correction")).get_input() or "").strip()
        if not corrected:
            messagebox.showwarning("VoxAI", _l("自动规则不支持删除型替换。", "Automatic rules cannot delete text."), parent=self.window)
            return
        try:
            self.store.add_rule(wrong, corrected, scene=self.current_scene,
                                match_mode="anywhere" if len(wrong) >= 3 else "context")
            self._reload()
        except ValueError as exc:
            messagebox.showwarning("VoxAI", str(exc), parent=self.window)

    def _toggle(self, rule):
        self.store.set_enabled(rule.id, not rule.enabled)
        self._reload()

    def _promote(self, rule):
        self.store.promote(rule.id)
        self._reload()

    def _delete(self, rule):
        if messagebox.askyesno("VoxAI", _l(f"删除规则“{rule.wrong} → {rule.corrected}”？", f"Delete rule '{rule.wrong} → {rule.corrected}'?" ),
                               parent=self.window):
            self.store.remove(rule.id)
            self._reload()

    def _edit(self, rule):
        wrong = (ctk.CTkInputDialog(
            text=_l("错误词或短语", "Incorrect word or phrase"), title=_l("编辑纠错", "Edit correction")).get_input() or "").strip()
        if not wrong:
            return
        corrected = (ctk.CTkInputDialog(
            text=_l(f"“{wrong}”应改为", f"Replace '{wrong}' with"), title=_l("编辑纠错", "Edit correction")).get_input() or "").strip()
        if not corrected:
            messagebox.showwarning("VoxAI", _l("自动规则不支持删除型替换。", "Automatic rules cannot delete text."), parent=self.window)
            return
        self.store.update_rule(rule.id, wrong=wrong, corrected=corrected)
        self._reload()

    def _switch_match(self, rule):
        target = "context" if rule.match_mode == "anywhere" else "anywhere"
        if target == "anywhere" and len(rule.wrong) <= 2:
            if not messagebox.askyesno(
                    "VoxAI", _l("短词在任何位置替换可能误伤正常文字，仍要启用吗？", "Replacing a short term anywhere may affect valid text. Enable it anyway?"),
                    parent=self.window):
                return
        self.store.update_rule(rule.id, match_mode=target)
        self._reload()

    def _undo(self):
        count = self.store.undo_last_learning()
        if count:
            messagebox.showinfo("VoxAI", _l(f"已撤销最近学习的 {count} 条规则。", f"Undid {count} recently learned rule(s)."),
                                parent=self.window)
        else:
            messagebox.showinfo("VoxAI", _l("本次运行中没有可撤销的学习记录。", "There is no learning action to undo in this session."),
                                parent=self.window)
        self._reload()

    def _close(self):
        try:
            self.window.destroy()
        finally:
            if self.on_close:
                self.on_close()

