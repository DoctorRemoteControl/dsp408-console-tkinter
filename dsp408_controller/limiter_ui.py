"""Tk output limiter table and complete-record editor."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .limiters import RATIO_LABELS, LimiterState, LimiterValues, encode_limiter
from .protocol import FIR_FIRMWARE, FIRST_OUTPUT, DspError
from .widgets import Combobox

LIMITER_COLUMNS = ("output", "limiter_threshold", "limiter_ratio", "limiter_attack", "limiter_release", "limiter_knee")


@dataclass(frozen=True)
class LimiterEdit:
    values: LimiterValues
    baseline: LimiterState


class LimiterEditor:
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
        self.refresh = ttk.Button(panel, command=self.read)
        self.refresh.grid(row=0, column=0, sticky="e", pady=(0, 8))
        controller.labels.append((self.refresh, "refresh"))
        self.table = ttk.Treeview(panel, columns=LIMITER_COLUMNS, show="headings", height=8, selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew")
        for column, width in zip(LIMITER_COLUMNS, (138, 105, 82, 98, 98, 85)):
            self.table.column(column, width=width, minwidth=width, anchor="w")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.select_output())

        self.form = ttk.Frame(panel)
        self.form.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.selected_label = tk.StringVar()
        ttk.Label(self.form, textvariable=self.selected_label, style="Heading.TLabel").grid(
            row=0, column=0, columnspan=6, sticky="w", pady=(0, 6),
        )
        self.fields = tuple(tk.StringVar() for _ in range(4))
        self.entries = []
        for column, key, variable in zip((0, 2, 3, 4), (LIMITER_COLUMNS[i] for i in (1, 3, 4, 5)), self.fields):
            controller.label(self.form, key).grid(row=1, column=column, sticky="w", padx=(0, 8))
            entry = ttk.Entry(self.form, textvariable=variable, width=9)
            entry.grid(row=2, column=column, sticky="w", padx=(0, 8))
            entry.bind("<Return>", lambda _event: self.apply())
            self.entries.append(entry)
        self.ratio_label = controller.label(self.form, "limiter_ratio")
        self.ratio_label.grid(row=1, column=1, sticky="w")
        self.ratio = Combobox(self.form, values=RATIO_LABELS, width=8, state="readonly")
        self.ratio.grid(row=2, column=1, sticky="w", padx=(0, 8))
        self.apply_button = ttk.Button(self.form, command=self.apply)
        self.apply_button.grid(row=2, column=5, sticky="e")
        controller.labels.append((self.apply_button, "apply"))
        self.note = tk.StringVar()
        ttk.Label(panel, textvariable=self.note, style="Firmware.TLabel").grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Label(panel, textvariable=controller.status, wraplength=515).grid(row=4, column=0, sticky="w", pady=(4, 0))
        self.rows: tuple[LimiterState | None, ...] = ()
        self.output: int | None = None

    def change_language(self):
        self.window.title(self.controller.tr("limiters"))
        for column in LIMITER_COLUMNS:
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
        self.output = None
        self.render_rows()
        self.load_row()

    def read(self):
        if self.window.state() == "withdrawn" or not self.controller.can_request_dynamics():
            return
        self.clear()
        self.controller.queue_edit((FIRST_OUTPUT, "limiter_read", None))

    def show_rows(self, rows):
        if self.window.state() == "withdrawn":
            return
        self.rows = rows
        self.table.configure(height=len(rows))
        self.render_rows()
        first = next((index for index, row in enumerate(rows, FIRST_OUTPUT) if row is not None), None)
        if first is not None:
            self.table.selection_set(str(first))
            self.select_output()

    def show_readback(self, index, actual):
        if not self.rows:
            return
        rows = list(self.rows)
        rows[index - FIRST_OUTPUT] = actual
        self.rows = tuple(rows)
        self.render_rows()
        if self.output == index:
            self.load_row()

    def render_rows(self):
        fir = self.controller.firmware.get() == FIR_FIRMWARE
        self.table.configure(displaycolumns=LIMITER_COLUMNS if fir else tuple(c for c in LIMITER_COLUMNS if c != "limiter_ratio"))
        if not self.rows:
            self.table.delete(*self.table.get_children())
            return
        for index, row in enumerate(self.rows, FIRST_OUTPUT):
            cells = ("—",) * 5
            if row is not None:
                values = row.values
                ratio = values.ratio
                if ratio is not None and ratio < len(RATIO_LABELS):
                    ratio = f"{ratio} · {RATIO_LABELS[ratio]}"
                cells = (self.controller.format_db(values.threshold_db, 1), "—" if ratio is None else ratio,
                         values.attack_ms, values.release_ms, values.knee_db)
            values = (self.controller.rows[index].label.get(), *cells)
            if self.table.exists(str(index)):
                self.table.item(str(index), values=values)
            else:
                self.table.insert("", "end", iid=str(index), values=values)

    def select_output(self):
        selection = self.table.selection()
        output = int(selection[0]) if selection and self.rows else None
        if output != self.output:
            self.output = output
            self.load_row()
        self.update_controls()

    def active_row(self):
        return self.rows[self.output - FIRST_OUTPUT] if self.output is not None and self.rows else None

    def target_selected(self):
        return self.output is not None and self.table.selection() == (str(self.output),)

    def load_row(self):
        row = self.active_row()
        self.selected_label.set("" if self.output is None else self.controller.rows[self.output].label.get())
        if row is None:
            texts = ("", "", "", "")
            self.ratio.set("")
        else:
            values = row.values
            texts = (self.controller.format_number(values.threshold_db, 1), str(values.attack_ms),
                     str(values.release_ms), str(values.knee_db))
            if values.ratio is not None and values.ratio < len(RATIO_LABELS):
                self.ratio.current(values.ratio)
            else:
                self.ratio.set("")
        for field, text in zip(self.fields, texts):
            field.set(text)

    def update_controls(self):
        controller = self.controller
        row = self.active_row()
        fir = controller.firmware.get() == FIR_FIRMWARE
        self.refresh.configure(state="normal" if controller.can_request_dynamics() else "disabled")
        if fir:
            self.ratio.grid()
            self.ratio_label.grid()
        else:
            self.ratio.grid_remove()
            self.ratio_label.grid_remove()
        read_only = controller.dynamics_read_only()
        self.note.set(controller.tr("read_only") if read_only else
                      controller.tr("limiter_outside_range") if row is not None and not row.writable else "")
        if not read_only and row is not None and row.writable:
            self.form.grid()
        else:
            self.form.grid_remove()
        editable = controller.can_edit_dynamics() and self.target_selected() and row is not None and row.writable
        for widget in (*self.entries, self.apply_button):
            widget.configure(state="normal" if editable else "disabled")
        self.ratio.configure(state="readonly" if editable and fir else "disabled")

    def apply(self):
        if self.apply_button.instate(("disabled",)) or not self.target_selected():
            return
        try:
            threshold, attack, release, knee = (field.get().strip().replace(",", ".") for field in self.fields)
            fir = self.controller.firmware.get() == FIR_FIRMWARE
            target = LimiterValues(float(threshold), self.ratio.current() if fir else None,
                                   int(attack), int(release), float(knee))
            encode_limiter(self.controller.firmware.get(), target)
        except (ValueError, DspError):
            self.controller.set_status("invalid_limiter")
            return
        self.controller.queue_edit((self.output, "limiter_write", LimiterEdit(target, self.active_row())))
