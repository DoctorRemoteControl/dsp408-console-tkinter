"""Tk input gate table and verified LAN editor."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .gates import GateState, GateValues, encode_gate
from .protocol import DspError

COLUMNS = ("input", "limiter_threshold", "limiter_attack", "limiter_release", "hold")


@dataclass(frozen=True)
class GateEdit:
    values: GateValues
    baseline: GateState


class GateEditor:
    def __init__(self, controller):
        self.controller = controller
        self.rows: tuple[GateState | None, ...] = ()
        self.input: int | None = None
        self.window = tk.Toplevel(controller.root, background="#131b20")
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())

        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        self.refresh = ttk.Button(panel, command=self.read)
        self.refresh.grid(row=0, column=0, sticky="e", pady=(0, 8))
        controller.labels.append((self.refresh, "refresh"))
        self.table = ttk.Treeview(panel, columns=COLUMNS, show="headings", height=4, selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew")
        for column, width in zip(COLUMNS, (138, 105, 95, 95, 95)):
            self.table.column(column, width=width, minwidth=width, anchor="w")
        self.table.bind("<<TreeviewSelect>>", self.select_input)

        self.form = ttk.Frame(panel)
        self.form.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.selected_label = tk.StringVar()
        ttk.Label(self.form, textvariable=self.selected_label, style="Heading.TLabel").grid(
            row=0, column=0, columnspan=5, sticky="w", pady=(0, 6),
        )
        self.fields = tuple(tk.StringVar() for _ in COLUMNS[1:])
        self.entries = []
        for column, (key, variable) in enumerate(zip(COLUMNS[1:], self.fields)):
            controller.label(self.form, key).grid(row=1, column=column, sticky="w", padx=(0, 8))
            entry = ttk.Entry(self.form, textvariable=variable, width=9)
            entry.grid(row=2, column=column, sticky="w", padx=(0, 8))
            entry.bind("<Return>", lambda _event: self.apply())
            self.entries.append(entry)
        self.apply_button = ttk.Button(self.form, command=self.apply)
        self.apply_button.grid(row=2, column=4, sticky="e")
        controller.labels.append((self.apply_button, "apply"))
        self.note = tk.StringVar()
        ttk.Label(panel, textvariable=self.note, wraplength=510).grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Label(panel, textvariable=controller.status, wraplength=510).grid(row=4, column=0, sticky="w", pady=(4, 0))

    def change_language(self):
        self.window.title(self.controller.tr("gates"))
        for column in COLUMNS:
            self.table.heading(column, text=self.controller.tr(column))
        self.render_rows()

    def show(self):
        if not self.controller.can_request_dynamics():
            return
        if self.window.state() == "withdrawn":
            self.window.deiconify()
            self.read()
        self.window.lift()

    def hide(self):
        self.window.withdraw()
        if self.rows:
            self.clear()

    def clear(self):
        self.rows = ()
        self.input = None
        self.table.delete(*self.table.get_children())
        self.load_row()

    def read(self):
        if self.window.state() != "withdrawn" and self.controller.can_request_dynamics():
            self.clear()
            self.controller.queue_edit((0, "gate_read", None))

    def show_rows(self, rows):
        if self.window.state() == "withdrawn":
            return
        self.rows = rows
        self.table.configure(height=len(rows))
        self.render_rows()
        self.table.selection_set(str(next((index for index, row in enumerate(rows) if row is not None), 0)))
        self.select_input()

    def show_readback(self, index, actual):
        if self.rows:
            self.rows = (*self.rows[:index], actual, *self.rows[index + 1:])
            self.render_rows()
            if self.input == index:
                self.load_row()

    def render_rows(self):
        for index, row in enumerate(self.rows):
            cells = ("—",) * 4
            if row is not None:
                values = row.values
                cells = (self.controller.format_db(values.threshold_db, 1), values.attack_ms,
                         values.release_ms, values.hold_ms)
            fields = (self.controller.rows[index].label.get(), *cells)
            if self.table.exists(str(index)):
                self.table.item(str(index), values=fields)
            else:
                self.table.insert("", "end", iid=str(index), values=fields)

    def select_input(self, _event=None):
        selection = self.table.selection()
        index = int(selection[0]) if selection and self.rows else None
        if index != self.input:
            self.input = index
            self.load_row()
        self.update_controls()

    def active_row(self) -> GateState | None:
        return self.rows[self.input] if self.input is not None and self.rows else None

    def target_selected(self):
        return self.input is not None and self.table.selection() == (str(self.input),)

    def load_row(self):
        self.selected_label.set("" if self.input is None else self.controller.rows[self.input].label.get())
        row = self.active_row()
        texts = ("",) * 4
        if row is not None:
            values = row.values
            texts = (self.controller.format_number(values.threshold_db, 1),
                     str(values.attack_ms), str(values.release_ms), str(values.hold_ms))
        for field, text in zip(self.fields, texts):
            field.set(text)

    def update_controls(self):
        controller = self.controller
        read_only = controller.dynamics_read_only()
        row = self.active_row()
        self.refresh.configure(state="normal" if controller.can_request_dynamics() else "disabled")
        if row is not None and not read_only:
            self.form.grid()
        else:
            self.form.grid_remove()
        note = ""
        if read_only:
            note = controller.tr("read_only")
        elif row is None and self.rows:
            note = controller.tr("gate_unavailable")
        elif row is not None and (row.release_raw < 9 or row.hold_raw < 9):
            note = controller.tr("gate_short_time")
        self.note.set(note)
        editable = controller.can_edit_dynamics() and self.target_selected() and row is not None
        for widget in (*self.entries, self.apply_button):
            widget.configure(state="normal" if editable else "disabled")

    def apply(self):
        if self.apply_button.instate(("disabled",)) or not self.target_selected():
            return
        baseline = self.active_row()
        if baseline is None:
            return
        try:
            threshold, attack, release, hold = (field.get().strip() for field in self.fields)
            values = GateValues(float(threshold.replace(",", ".")), int(attack), int(release), int(hold))
            encode_gate(values)
        except (ValueError, DspError):
            self.controller.set_status("invalid_gate")
            return
        self.controller.queue_edit((self.input, "gate_write", GateEdit(values, baseline)))
