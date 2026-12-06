"""A single read-only inventory and narrowly confirmed recycle workflow."""
from pathlib import Path
from queue import Empty, Queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk
from tkinter import font as tkfont

import customtkinter as ctk

from core.disk_inventory import (
    MAX_RECYCLE_FILES, Rule, apply_plan, inventory, known_rules, recycle_file,
    selection_plan, volume_usage,
)
from utils.monitors import tk_dpi_scale


def size_text(size):
    size = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


class DiskManager:
    def __init__(self, parent, application: Path, busy=None, on_audit=None):
        self.application = application
        self.busy = busy or (lambda: False)
        self.audit = on_audit or (lambda _text: None)
        self.extra = []
        self.rows = {}
        self._all_groups = ()
        self._volumes = ()
        self._drive_label = "全部本机盘"
        self.chosen = set()
        self.jobs = Queue()
        self.cancelled = threading.Event()
        self.active = ""
        self.confirm = None
        self._last_operation = ""
        self.window = ctk.CTkToplevel(parent)
        self.window.title("磁盘管理 · 整理与空间")
        self.window.geometry("1120x630")
        self.window.minsize(680, 430)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.configure(takefocus=True)

        top = ctk.CTkFrame(self.window, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(top, text="整理与空间", font=("Microsoft YaHei", 20, "bold")).pack(side="left")
        self.cancel_btn = ctk.CTkButton(top, text="停止", width=66, state="disabled",
                                        command=self.cancelled.set)
        self.cancel_btn.pack(side="right", padx=(8, 0))
        self.scan_btn = ctk.CTkButton(top, text="重新盘点", width=92, command=self.refresh)
        self.scan_btn.pack(side="right", padx=(8, 0))
        self.add_btn = ctk.CTkButton(top, text="添加只读目录", width=118, command=self.add_folder)
        self.add_btn.pack(side="right")
        drive_bar = ctk.CTkFrame(self.window, fg_color="transparent")
        drive_bar.pack(fill="x", padx=14)
        ctk.CTkLabel(drive_bar, text="盘符：").pack(side="left")
        self.drive_combo = ctk.CTkComboBox(
            drive_bar, values=[self._drive_label], width=120,
            state="readonly", command=self.change_drive)
        self.drive_combo.set(self._drive_label)
        self.drive_combo.pack(side="left", padx=(0, 10))
        self.volumes = ctk.CTkLabel(drive_bar, text="", anchor="w", justify="left", wraplength=490)
        self.volumes.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(self.window,
                     text="默认不勾选。仅已知可重建项可回收；未知的 AI 输出只展示。盘点大小是文件逻辑体积。",
                     anchor="w", justify="left", wraplength=615).pack(fill="x", padx=14, pady=(0, 8))

        body = ctk.CTkFrame(self.window)
        body.pack(fill="both", expand=True, padx=14, pady=4)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        columns = ("check", "category", "name", "size", "status", "reason")
        self._table_style = ttk.Style(self.window)
        self._table_font = tkfont.Font(root=self.window, family="Microsoft YaHei UI", size=-14)
        self._table_scale = None
        self._col_sizes = dict(zip(columns, (44, 108, 196, 115, 128, 380)))
        self.table = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse",
                                  style="VoxDisk.Treeview")
        for name, title, width in zip(
                columns, ("选", "分类", "来源", "已盘点大小", "能否清理", "重建说明"),
                (42, 106, 185, 100, 124, 370)):
            self.table.heading(name, text=title)
            self.table.column(name, width=width, minwidth=width,
                              stretch=name in ("name", "reason"),
                              anchor="center" if name in ("check", "size", "status") else "w")
        vertical = ttk.Scrollbar(body, orient="vertical", command=self.table.yview)
        horizontal = ttk.Scrollbar(body, orient="horizontal", command=self.table.xview)
        self.table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.table.bind("<Button-1>", self.click)
        self.table.bind("<space>", self.space)
        self.table.bind("<<TreeviewSelect>>", self.detail)
        self.window.bind("<Configure>", self._table_metrics, add="+")
        self._table_metrics()

        self.location = ctk.CTkLabel(self.window, text="选择一行可查看完整路径。", anchor="w",
                                     justify="left", wraplength=610)
        self.location.pack(fill="x", padx=14, pady=(4, 0))
        bottom = ctk.CTkFrame(self.window, fg_color="transparent")
        bottom.pack(fill="x", padx=14, pady=(4, 12))
        self.status = ctk.CTkLabel(bottom, text="", anchor="w", justify="left", wraplength=460)
        self.status.pack(side="left", fill="x", expand=True)
        self.review_btn = ctk.CTkButton(bottom, text="预览所选清单", width=125,
                                       command=self.review, state="disabled")
        self.review_btn.pack(side="right", padx=(10, 0))
        self.show()
        self.refresh()
        self.window.after(90, self.poll)

    def exists(self):
        return bool(self.window.winfo_exists())

    def show(self):
        self.window.deiconify()
        self.window.lift()

    def _table_metrics(self, _event=None):
        scale = max(0.8, min(3.5, tk_dpi_scale(self.window)))
        try:
            scale = max(scale, min(3.5, self.window._get_window_scaling()))
        except AttributeError:
            pass
        size = max(12, round(14 * scale))
        if size == self._table_scale:
            return
        self._table_scale = size
        self._table_font.configure(size=-size)
        self._table_style.configure(
            "VoxDisk.Treeview", font=self._table_font,
            rowheight=int(self._table_font.metrics("linespace")) + max(8, round(8 * scale)))
        self._table_style.configure("VoxDisk.Treeview.Heading", font=self._table_font,
                                    padding=(4, max(3, round(3 * scale))))
        for key, value in self._col_sizes.items():
            self.table.column(key, width=round(value * scale), minwidth=round(value * scale))

    def cancel_work(self):
        self.cancelled.set()

    def close(self):
        self.cancel_work()
        if self.active == "apply":
            self.status.configure(text="正在停止回收；此文件处理完成后才能关闭窗口。")
            return
        self.window.destroy()

    def add_folder(self):
        if self.active:
            return
        path = filedialog.askdirectory(parent=self.window, title="添加只读盘点目录")
        if not path:
            return
        folder = Path(path)
        if folder == Path(folder.anchor):
            self.status.configure(text="请选具体文件夹，不扫描整个磁盘。")
            return
        if not any(rule.root == folder for rule in self.extra):
            self.extra.append(Rule(f"手动目录 · {folder.name}", "手动盘点", folder,
                                   "只读盘点；不依据文件夹名推测是否可重建"))
        self.refresh()

    def _start(self, name, work):
        if self.active:
            return
        self.active = name
        self.cancelled.clear()
        for button in (self.scan_btn, self.add_btn, self.review_btn, self.drive_combo):
            button.configure(state="disabled")
        self.cancel_btn.configure(state="normal")

        def run():
            try:
                self.jobs.put((name, work(), False))
            except Exception:
                self.jobs.put((name, None, True))
        threading.Thread(target=run, name=f"VoxAI-Disk-{name}", daemon=True).start()

    def refresh(self, _keep_status=False):
        if self.active:
            return
        self.chosen.clear()
        self.rows.clear()
        self.table.delete(*self.table.get_children())
        if not _keep_status:
            self._last_operation = ""
            self.status.configure(text="正在盘点已知目录；录音和识别期间自动让出。")
        extras = tuple(self.extra)
        self._start("scan", lambda: (
            volume_usage(), inventory([*known_rules(self.application), *extras],
                                      self.cancelled.is_set, self.busy)))

    def poll(self):
        try:
            name, data, error = self.jobs.get_nowait()
        except Empty:
            self.window.after(90, self.poll)
            return
        self.active = ""
        self.cancel_btn.configure(state="disabled")
        self.scan_btn.configure(state="normal")
        self.add_btn.configure(state="normal")
        self.drive_combo.configure(state="readonly")
        if error:
            self.status.configure(text="操作未能完成。未尝试永久删除；请重新盘点核对。")
        elif name == "scan":
            if self.cancelled.is_set():
                self.status.configure(text="盘点已停止，不会回收任何文件。")
            else:
                self.render(*data)
        elif name == "apply":
            done, skipped, failed, size = data
            msg = (f"已回收 {done} 个（{size_text(size)}），跳过 {skipped} 个，失败 {failed} 个。"
                   "实际空闲空间以磁盘显示为准。")
            self.audit(msg)
            self._last_operation = msg
            self.status.configure(text=msg)
            self.refresh(_keep_status=True)
        self.window.after(90, self.poll)

    def render(self, disks, groups):
        self._all_groups = tuple(groups)
        self._volumes = tuple(disks)
        choices = ["全部本机盘", *(name.rstrip("\\") for name, _, _ in disks)]
        choices = list(dict.fromkeys([*choices, *(g.rule.root.drive for g in groups if g.rule.root.drive)]))
        self.drive_combo.configure(values=choices)
        if self._drive_label not in choices:
            self._drive_label = choices[0]
        self.drive_combo.set(self._drive_label)
        self._render_current_drive()

    def change_drive(self, value):
        if self.active or self.confirm or value not in self.drive_combo.cget("values"):
            self.drive_combo.set(self._drive_label)
            return
        self._drive_label = value
        self._last_operation = ""
        self._render_current_drive()

    def _render_current_drive(self):
        all_drives = self._drive_label == "全部本机盘"
        selected = self._drive_label.casefold()
        disks = [d for d in self._volumes if all_drives or d[0].rstrip("\\").casefold() == selected]
        groups = [g for g in self._all_groups
                  if all_drives or g.rule.root.drive.casefold() == selected]
        self.chosen.clear()
        self.table.delete(*self.table.get_children())
        self.location.configure(text="选择一行可查看完整路径。")
        self.volumes.configure(text="　　".join(
            f"{disk} 空闲 {size_text(free)} / {size_text(total)}" for disk, total, free in disks))
        self.rows = {str(index): group for index, group in enumerate(groups)}
        for key, group in self.rows.items():
            rule = group.rule
            size = ("≥ " if group.partial else "") + size_text(group.logical_bytes)
            self.table.insert("", "end", iid=key, values=(
                "☐" if group.status == "可勾选" else "—", rule.category, rule.name,
                size, group.status, rule.reason))
        self._selection_status()

    def toggle(self, row):
        group = self.rows.get(row)
        if self.active or group is None or group.status != "可勾选":
            return
        if row in self.chosen:
            self.chosen.remove(row)
        else:
            self.chosen.add(row)
        self.table.set(row, "check", "☑" if row in self.chosen else "☐")
        self._selection_status()

    def click(self, event):
        row = self.table.identify_row(event.y)
        if row and self.table.identify_column(event.x) == "#1":
            self.table.selection_set(row)
            self.table.focus(row)
            self.toggle(row)
            self.detail()
            return "break"
        return None

    def space(self, _event):
        row = self.table.focus()
        if row:
            self.toggle(row)
        return "break"

    def detail(self, _event=None):
        selected = self.table.selection()
        group = self.rows.get(selected[0]) if selected else None
        if group:
            self.location.configure(
                text=f"{group.rule.root}\n盘点 {group.file_count} 个文件｜本次可选 {len(group.items) if group.status == '可勾选' else 0} 个")

    def plan(self):
        return selection_plan([group for key, group in self.rows.items() if key in self.chosen])

    def _selection_status(self):
        plan = self.plan()
        if len(plan) > MAX_RECYCLE_FILES:
            msg = f"本批超过 {MAX_RECYCLE_FILES} 个文件。请减少勾选的清单项。"
        elif plan:
            msg = f"已勾选 {len(self.chosen)} 项、{len(plan)} 个文件 · {size_text(sum(item.size for _, item in plan))}"
        else:
            msg = self._last_operation or f"共 {len(self.rows)} 项。勾选后才可预览回收。"
        self.status.configure(text=msg)
        self.review_btn.configure(state="normal" if 0 < len(plan) <= MAX_RECYCLE_FILES else "disabled")

    def review(self):
        plan = self.plan()
        if self.active or self.confirm or not 0 < len(plan) <= MAX_RECYCLE_FILES:
            return
        dialog = self.confirm = ctk.CTkToplevel(self.window)
        dialog.title("确认清理范围")
        dialog.geometry("800x500")
        dialog.transient(self.window)
        ctk.CTkLabel(dialog, text=(
            f"仅将下面 {len(plan)} 个文件（{size_text(sum(item.size for _, item in plan))}）交给 Windows 回收站。"
            "\n文件变化、软件仍在使用或回收失败会跳过；不要同意系统的永久删除提示。"),
            wraplength=675, justify="left").pack(fill="x", padx=14, pady=12)
        paths = ctk.CTkTextbox(dialog, wrap="none")
        paths.pack(fill="both", expand=True, padx=14)
        paths.insert("end", "\n".join(str(item.path) for _, item in plan))
        paths.configure(state="disabled")
        footer = ctk.CTkFrame(dialog, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=12)

        def dismiss():
            self.confirm = None
            dialog.destroy()

        def approve():
            dismiss()
            self.status.configure(text="正在逐项复验并回收已确认文件…")
            self._start("apply", lambda: apply_plan(plan, recycle_file, self.cancelled.is_set))

        ctk.CTkButton(footer, text="取消", command=dismiss, width=85).pack(side="left")
        ctk.CTkButton(footer, text="确认移入回收站", command=approve, width=145).pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", dismiss)
        dialog.bind("<Escape>", lambda _event: dismiss())
        dialog.after(80, dialog.grab_set)
