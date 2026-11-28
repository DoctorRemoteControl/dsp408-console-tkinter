"""Tk preset directory and explicitly selected recall action."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .presets import PresetSlot, encode_preset_name
from .protocol import ActivePreset, DspError


@dataclass(frozen=True)
class StoreEdit:
    slot: PresetSlot
    name: str
    overwrite: bool


class PresetEditor:
    def __init__(self, controller):
        self.controller = controller
        self.window = tk.Toplevel(controller.root, background="#131b20")
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())

        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        self.active_text = tk.StringVar()
        ttk.Label(panel, textvariable=self.active_text, style="Firmware.TLabel").grid(row=0, column=0, sticky="w")
        self.refresh = ttk.Button(panel, command=self.read)
        self.refresh.grid(row=0, column=1, padx=(8, 0), sticky="e")
        controller.labels.append((self.refresh, "refresh"))

        self.table = ttk.Treeview(panel, columns=("slot", "name", "state"), show="headings", height=10,
                                  selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew", pady=(10, 8))
        for column, width in (("slot", 66), ("name", 230), ("state", 96)):
            self.table.column(column, width=width, minwidth=width, anchor="w")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=self.table.yview)
        scroll.grid(row=1, column=1, sticky="nsw", pady=(10, 8))
        self.table.configure(yscrollcommand=scroll.set)
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.select_slot())

        self.selected_text = tk.StringVar()
        ttk.Label(panel, textvariable=self.selected_text).grid(row=2, column=0, sticky="w")
        self.load_button = ttk.Button(panel, command=self.load, style="Accent.TButton")
        self.load_button.grid(row=2, column=1, padx=(8, 0), sticky="e")
        controller.labels.append((self.load_button, "load_preset"))
        controller.label(panel, "preset_replaces_settings").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(6, 0),
        )
        self.store_form = ttk.Frame(panel)
        self.store_form.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.store_form.columnconfigure(0, weight=1)
        controller.label(self.store_form, "store_preset_name").grid(row=0, column=0, sticky="w")
        self.store_name = tk.StringVar()
        self.name_entry = ttk.Entry(self.store_form, textvariable=self.store_name, width=20)
        self.name_entry.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.name_entry.bind("<Return>", lambda _event: self.store())
        self.save_button = ttk.Button(self.store_form, command=self.store)
        self.save_button.grid(row=1, column=1, sticky="e")
        controller.labels.append((self.save_button, "store_preset"))
        self.overwrite = tk.BooleanVar()
        self.overwrite_button = ttk.Checkbutton(self.store_form, variable=self.overwrite, command=self.update_controls)
        self.overwrite_button.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Label(panel, textvariable=controller.status, wraplength=515).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(8, 0),
        )

        self.active: ActivePreset | None = None
        self.slots: tuple[PresetSlot, ...] = ()
        self.selected: int | None = None
        self.store_name.trace_add("write", lambda *_: self.update_controls())

    def change_language(self):
        self.window.title(self.controller.tr("presets"))
        for column, key in (("slot", "preset_slot"), ("name", "preset_name"), ("state", "status")):
            self.table.heading(column, text=self.controller.tr(key))
        self.render()
        self.update_controls()

    def show(self):
        if not self.controller.can_request_presets():
            return
        if self.window.state() == "withdrawn":
            self.window.deiconify()
            self.read()
        self.window.lift()

    def hide(self):
        self.window.withdraw()
        if self.slots:
            self.clear()

    def clear(self):
        self.active = None
        self.slots = ()
        self.selected = None
        self.render()
        self.reset_store_input()

    def read(self):
        if self.window.state() == "withdrawn" or not self.controller.can_request_presets():
            return
        self.clear()
        self.controller.queue_edit((0, "preset_read", None))

    def show_directory(self, directory):
        if self.window.state() == "withdrawn":
            return
        self.active = directory.active
        self.slots = directory.slots
        self.render()
        index = self.active.slot if self.active.slot is not None and self.slots[self.active.slot].occupied else 0
        self.table.selection_set(str(index))
        self.table.see(str(index))
        self.select_slot()

    def show_current(self, slot: PresetSlot, active: ActivePreset | None):
        if not self.slots:
            return
        slots = list(self.slots)
        slots[slot.number] = slot
        self.slots = tuple(slots)
        if active is not None:
            self.active = active
        self.render()
        if slot.number == self.selected:
            self.reset_store_input()

    def render(self):
        self.active_text.set(self.controller.format_active_preset(self.active))
        if not self.slots:
            self.table.delete(*self.table.get_children())
            self.selected_text.set("")
            return
        for slot in self.slots:
            state = ""
            if not slot.occupied:
                state = self.controller.tr("preset_empty")
            elif self.active is not None and slot.number == self.active.slot:
                state = self.controller.tr("preset_active")
            values = (slot.label, slot.name or "—", state)
            iid = str(slot.number)
            if self.table.exists(iid):
                self.table.item(iid, values=values)
            else:
                self.table.insert("", "end", iid=iid, values=values)
        self.render_selection()

    def select_slot(self):
        selection = self.table.selection()
        if self.selected is not None and not self.controller.can_request_presets():
            if selection != (str(self.selected),):
                self.table.selection_set(str(self.selected))
            return
        selected = int(selection[0]) if selection and self.slots else None
        if selected != self.selected:
            self.selected = selected
            self.reset_store_input()
        self.render_selection()
        self.update_controls()

    def render_selection(self):
        slot = self.selected_slot()
        self.selected_text.set("" if slot is None else f"{slot.label} · {slot.name or '—'}")

    def selected_slot(self):
        if self.selected is None or self.selected >= len(self.slots):
            return None
        if self.table.selection() != (str(self.selected),):
            return None
        return self.slots[self.selected]

    def update_controls(self):
        ready = self.controller.can_request_presets()
        self.refresh.configure(state="normal" if ready else "disabled")
        slot = self.selected_slot()
        self.load_button.configure(state="normal" if ready and slot is not None and slot.occupied else "disabled")
        if slot is None or not slot.number:
            self.store_form.grid_remove()
            self.save_button.configure(state="disabled")
            return
        self.store_form.grid()
        self.name_entry.configure(state="normal" if ready else "disabled")
        if slot.occupied:
            self.overwrite_button.configure(
                text=self.controller.tr("confirm_preset_overwrite").format(slot=slot.label),
                state="normal" if ready else "disabled",
            )
            self.overwrite_button.grid()
        else:
            self.overwrite_button.grid_remove()
        can_store = ready and (not slot.occupied or self.overwrite.get())
        try:
            encode_preset_name(self.store_name.get())
        except DspError:
            can_store = False
        self.save_button.configure(state="normal" if can_store else "disabled")

    def reset_store_input(self):
        slot = self.selected_slot()
        self.overwrite.set(False)
        self.store_name.set(slot.name or "" if slot is not None and slot.number else "")

    def load(self):
        slot = self.selected_slot()
        if self.controller.can_request_presets() and slot is not None and slot.occupied:
            self.controller.queue_edit((slot.number, "preset_recall", slot))

    def store(self):
        slot = self.selected_slot()
        if not self.controller.can_request_presets() or slot is None or not slot.number:
            return
        if slot.occupied and not self.overwrite.get():
            return
        name = self.store_name.get()
        try:
            encode_preset_name(name)
        except DspError:
            self.controller.set_status("invalid_store_name")
            return
        self.controller.queue_edit((slot.number, "preset_store", StoreEdit(slot, name, slot.occupied)))
