"""Preview and explicitly confirm channel group changes."""

import tkinter as tk
from tkinter import messagebox, ttk

from .link_groups import (
    Endpoint, FIR_TAP_LIMIT, LinkEditPlan, LinkEditRequest, LinkEditStore, link_edit_layout, supports_link_edit,
)
from .protocol import CHANNELS, FIRST_OUTPUT, MINI_FIRMWARE, DspError


class LinkGroupEditor:
    def __init__(self, controller):
        self.controller = controller
        self.store = LinkEditStore()
        self.endpoint: Endpoint | None = None
        self.saved: LinkEditPlan | None = None
        self.preview: LinkEditPlan | None = None
        self.storage_error = False
        self.groups = ()

        window = self.window = tk.Toplevel(controller.root)
        window.withdraw()
        window.transient(controller.root)
        window.protocol("WM_DELETE_WINDOW", self.hide)
        window.bind("<Escape>", lambda _event: self.hide())
        body = ttk.Frame(window, padding=12)
        body.pack(fill="both", expand=True)
        self.table = ttk.Treeview(body, columns=("channel", "group"), show="headings", height=12,
                                  selectmode="extended")
        self.table.column("channel", width=80, stretch=False)
        self.table.column("group", width=460)
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.selection_changed)

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(10, 0))
        self.read_button = ttk.Button(actions, command=self.read)
        self.create = ttk.Button(actions, command=lambda: self.plan("create"))
        self.dissolve = ttk.Button(actions, command=lambda: self.plan("dissolve"))
        for button in (self.read_button, self.create, self.dissolve):
            button.pack(side="left", padx=(0, 8))
        self.impact = ttk.Label(body, wraplength=520, justify="left")
        self.impact.pack(fill="x", pady=(8, 0))
        confirmations = ttk.Frame(body)
        confirmations.pack(fill="x", pady=(6, 0))
        self.apply_button = ttk.Button(confirmations, command=self.apply)
        self.resume_button = ttk.Button(confirmations, command=self.resume)
        self.forget_button = ttk.Button(confirmations, command=self.forget)
        ttk.Label(body, textvariable=controller.status, wraplength=520).pack(fill="x", pady=(8, 0))

    def available(self):
        c = self.controller
        return bool(self.endpoint and c.settings and not c.stopped.is_set()
                    and supports_link_edit(c.firmware.get(), usb=c.mode.get() == "USB"))

    def ready(self):
        c = self.controller
        return self.available() and not c.change_pending and not c.meters_delayed

    def connected(self, endpoint):
        self.endpoint = endpoint
        self.saved = None
        self.storage_error = False
        if self.available():
            try:
                self.saved = self.store.load(endpoint)
            except DspError:
                self.storage_error = True

    def disconnected(self):
        self.endpoint = self.saved = self.preview = None
        self.storage_error = False
        self.groups = ()
        self.table.delete(*self.table.get_children())
        self.hide()

    def show(self):
        if not self.ready():
            return
        self.render_groups(self.groups)
        self.window.deiconify()
        self.window.lift()
        self.read()

    def hide(self):
        self.preview = None
        self.window.withdraw()

    def read(self):
        if self.ready():
            self.preview = None
            self.controller.queue_edit((0, "link_edit_read", None))

    def selected(self):
        return tuple(int(item) for item in self.table.selection())

    def selection_changed(self, _event=None):
        if self.preview is not None and set(self.selected()) != set(self.preview.edit.request.selected):
            self.preview = None
        self.update_controls()

    def plan(self, operation):
        button = self.create if operation == "create" else self.dissolve
        if button.instate(("disabled",)):
            return
        self.preview = None
        self.controller.queue_edit((0, "link_edit_plan", LinkEditRequest(operation, self.selected())))

    def apply(self):
        if not self.ready() or self.preview is None or self.saved is not None or self.storage_error:
            return
        try:
            self.store.save(self.preview)
        except (DspError, OSError):
            self.preview = None
            self.connected(self.endpoint)
            self.controller.set_status("link_edit_storage")
            self.update_controls()
            return
        self.saved, self.preview = self.preview, None
        self.controller.queue_edit((0, "link_edit_apply", self.saved))

    def resume(self):
        if self.ready() and self.saved is not None and self.saved.firmware == self.controller.firmware.get():
            self.controller.queue_edit((0, "link_edit_resume", self.saved))

    def forget(self):
        if not self.ready() or (self.saved is None and not self.storage_error):
            return
        tr = self.controller.tr
        if not messagebox.askyesno(tr("link_edit_forget"), tr("link_edit_forget_question"), parent=self.window):
            return
        if self.remove_saved():
            self.read()

    def remove_saved(self):
        try:
            self.store.remove(self.endpoint)
        except OSError:
            self.controller.set_status("link_edit_storage")
            return False
        self.saved = self.preview = None
        self.storage_error = False
        return True

    def render_groups(self, groups):
        self.groups = groups
        selected = self.table.selection()
        self.table.delete(*self.table.get_children())
        if not self.available():
            return
        tr = self.controller.tr
        for channel in link_edit_layout(self.controller.firmware.get()).channels:
            group = groups[channel] if groups else None
            if group is None:
                text = tr("link_group_unknown")
            elif group.members == (channel,):
                text = tr("link_group_independent")
            else:
                text = tr("link_group_members").format(owner=CHANNELS[group.owner],
                                                      members=", ".join(CHANNELS[index] for index in group.members))
            self.table.insert("", "end", iid=str(channel), values=(CHANNELS[channel], text))
        self.table.selection_set(tuple(item for item in selected if self.table.exists(item)))

    def change_language(self):
        tr = self.controller.tr
        self.window.title(tr("channel_links"))
        self.table.heading("channel", text=tr("channel"))
        self.table.heading("group", text=tr("link_group"))
        for button, key in ((self.read_button, "link_group_read"), (self.create, "link_edit_create"),
                            (self.dissolve, "link_edit_dissolve"), (self.apply_button, "link_edit_apply"),
                            (self.resume_button, "link_edit_resume"), (self.forget_button, "link_edit_forget")):
            button.configure(text=tr(key))
        self.render_groups(self.groups)
        self.update_controls()

    def update_controls(self):
        c = self.controller
        ready = self.ready()
        self.read_button.configure(state="normal" if ready else "disabled")
        selected = self.selected()
        groups = tuple(self.groups[channel] for channel in selected) if self.groups else ()
        can_plan = ready and self.saved is None and not self.storage_error
        can_create = (can_plan and len(selected) >= 2 and len({channel < FIRST_OUTPUT for channel in selected}) == 1
                      and bool(groups) and all(group is not None and len(group.members) == 1 for group in groups))
        can_dissolve = can_plan and len(groups) == 1 and groups[0] is not None and len(groups[0].members) > 1
        self.create.configure(state="normal" if can_create else "disabled")
        self.dissolve.configure(state="normal" if can_dissolve else "disabled")
        for button, visible, enabled in (
            (self.apply_button, self.preview is not None, can_plan),
            (self.resume_button, self.saved is not None,
             ready and self.saved is not None and self.saved.firmware == c.firmware.get()),
            (self.forget_button, self.saved is not None or self.storage_error, ready),
        ):
            if visible:
                button.pack(side="left", padx=(0, 8))
                button.configure(state="normal" if enabled else "disabled")
            else:
                button.pack_forget()
        self.impact.configure(text=self.impact_text())

    def impact_text(self):
        tr = self.controller.tr
        plan = self.saved or self.preview
        if plan is None:
            return tr("link_edit_storage" if self.storage_error else "link_edit_instructions")
        members = plan.edit.members
        if plan.edit.request.operation == "create":
            key = "link_edit_copy_fir" if plan.fir_taps is not None else "link_edit_copy"
            if plan.firmware in MINI_FIRMWARE:
                key = "link_edit_copy_mini_input" if members[0] < FIRST_OUTPUT else "link_edit_copy_mini_output"
            impact = tr(key).format(owner=CHANNELS[members[0]],
                                    members=", ".join(CHANNELS[index] for index in members[1:]))
        else:
            impact = tr("link_edit_keep").format(members=", ".join(CHANNELS[index] for index in members))
        slot = "F00" if plan.active_slot == 0 else f"U{plan.active_slot:02d}"
        lines = [tr("link_edit_preset").format(slot=slot, firmware=plan.firmware), impact]
        if plan.fir_taps is not None:
            lines.append(tr("link_edit_taps").format(taps=plan.fir_taps, limit=FIR_TAP_LIMIT))
        if self.saved is not None:
            lines.append(tr("link_edit_saved" if plan.firmware == self.controller.firmware.get() else "link_edit_device"))
        return "\n".join(lines)
