"""Tk FIR generator view and verified complete-record editor."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .fir_generator import (
    FILTER_TYPES, GENERATOR_OUTPUTS, WINDOWS, FirGeneratorState, FirGeneratorValues, encode_generator,
)
from .protocol import FIR_FIRMWARE, FIRST_OUTPUT, DspError
from .widgets import Combobox

COLUMNS = ("output", "filter_mode", "fir_window", "fir_hp", "fir_lp", "fir_taps")


@dataclass(frozen=True)
class FirGeneratorEdit:
    values: FirGeneratorValues
    baseline: FirGeneratorState


class FirGeneratorEditor:
    def __init__(self, controller):
        self.controller = controller
        self.rows: tuple[FirGeneratorState | None, ...] = ()
        self.selected: int | None = None
        self.frequency_texts = ("", "")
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
        self.table = ttk.Treeview(panel, columns=COLUMNS, show="headings", height=8, selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew")
        for column, width in zip(COLUMNS, (112, 105, 135, 110, 110, 72)):
            self.table.column(column, width=width, minwidth=width, anchor="w")
        self.table.bind("<<TreeviewSelect>>", self.select_output)

        self.form = ttk.Frame(panel)
        self.form.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.selected_label = tk.StringVar()
        ttk.Label(self.form, textvariable=self.selected_label, style="Heading.TLabel").grid(
            row=0, column=0, columnspan=6, sticky="w", pady=(0, 6),
        )
        self.kind = Combobox(self.form, state="readonly", width=11)
        self.window_choice = Combobox(self.form, state="readonly", width=17)
        self.fields = tuple(tk.StringVar() for _ in range(3))
        self.entries = tuple(ttk.Entry(self.form, textvariable=variable, width=9) for variable in self.fields)
        for column, (label, widget) in enumerate(zip(COLUMNS[1:], (self.kind, self.window_choice, *self.entries))):
            controller.label(self.form, label).grid(row=1, column=column, sticky="w", padx=(0, 8))
            widget.grid(row=2, column=column, sticky="w", padx=(0, 8))
            widget.bind("<Return>", lambda _event: self.apply())
        self.apply_button = ttk.Button(self.form, command=self.apply)
        self.apply_button.grid(row=2, column=5, sticky="e")
        controller.labels.append((self.apply_button, "apply"))
        self.note = tk.StringVar()
        ttk.Label(panel, textvariable=self.note, wraplength=590).grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Label(panel, textvariable=controller.status, wraplength=590).grid(row=4, column=0, sticky="w", pady=(4, 0))

    def change_language(self):
        controller = self.controller
        self.window.title(controller.tr("fir_generator"))
        for column in COLUMNS:
            self.table.heading(column, text=controller.tr(column))
        for widget, values in ((self.kind, tuple(self.kind_label(kind) for kind in FILTER_TYPES[:-1])),
                               (self.window_choice, tuple(self.window_label(i) for i in range(len(WINDOWS))))):
            index = widget.current()
            widget.configure(values=values)
            if index >= 0:
                widget.current(index)
        self.render_rows()

    def kind_label(self, kind):
        return self.controller.tr("fir_type_" + kind)

    def window_label(self, index):
        if index == 0:
            return self.controller.tr("fir_window_rectangular")
        if index == 5:
            return self.controller.tr("fir_window_sine")
        return WINDOWS[index]

    def show(self):
        if not self.controller.can_request_settings() or self.controller.firmware.get() != FIR_FIRMWARE:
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
        self.selected = None
        self.table.delete(*self.table.get_children())
        self.load_row()

    def read(self):
        if self.window.state() != "withdrawn" and self.controller.can_request_settings():
            self.clear()
            self.controller.queue_edit((FIRST_OUTPUT, "fir_generator_read", None))

    def show_rows(self, rows):
        if self.window.state() == "withdrawn":
            return
        self.rows = rows
        self.render_rows()
        first = next((index for index, row in enumerate(rows, FIRST_OUTPUT) if row is not None), FIRST_OUTPUT)
        self.table.selection_set(str(first))
        self.select_output()

    def show_readback(self, index, actual):
        if not self.rows:
            return
        relative = index - FIRST_OUTPUT
        self.rows = (*self.rows[:relative], actual, *self.rows[relative + 1:])
        self.render_rows()
        if self.selected == index:
            self.load_row()

    def render_rows(self):
        controller = self.controller
        for index, row in enumerate(self.rows, FIRST_OUTPUT):
            cells = ("—",) * 5
            if row is not None:
                values = row.values
                cells = (
                    self.kind_label(values.kind),
                    self.window_label(values.window) if values.window is not None else "—",
                    controller.format_number(values.high_pass_hz, 2) if values.high_pass_hz is not None else "—",
                    controller.format_number(values.low_pass_hz, 2) if values.low_pass_hz is not None else "—",
                    values.taps if values.taps is not None else "—",
                )
            items = (controller.rows[index].label.get(), *cells)
            if self.table.exists(str(index)):
                self.table.item(str(index), values=items)
            else:
                self.table.insert("", "end", iid=str(index), values=items)

    def active_row(self) -> FirGeneratorState | None:
        return self.rows[self.selected - FIRST_OUTPUT] if self.selected is not None and self.rows else None

    def target_selected(self):
        return self.selected is not None and self.table.selection() == (str(self.selected),)

    def select_output(self, _event=None):
        selection = self.table.selection()
        index = int(selection[0]) if selection and self.rows else None
        if index != self.selected:
            self.selected = index
            self.load_row()
        self.update_controls()

    def load_row(self):
        row = self.active_row()
        self.selected_label.set("" if self.selected is None else self.controller.rows[self.selected].label.get())
        self.kind.set("")
        self.window_choice.set("")
        hp, lp, taps = "", "", ""
        if row is not None and row.editable:
            values = row.values
            self.kind.current(row.kind_raw)
            self.window_choice.current(row.window_raw)
            hp = self.controller.format_number(values.high_pass_hz, 2)
            lp = self.controller.format_number(values.low_pass_hz, 2)
            taps = str(values.taps)
        self.frequency_texts = hp, lp
        for variable, value in zip(self.fields, (hp, lp, taps)):
            variable.set(value)

    def update_controls(self):
        controller = self.controller
        usb = controller.mode.get() == "USB"
        row = self.active_row()
        self.refresh.configure(state="normal" if controller.can_request_settings() else "disabled")
        show_editor = not usb and self.selected in GENERATOR_OUTPUTS and row is not None and row.editable
        if show_editor:
            self.form.grid()
        else:
            self.form.grid_remove()
        note = ""
        if usb:
            note = controller.tr("read_only")
        elif row is not None and row.values.kind == "external":
            note = controller.tr("fir_generator_external")
        elif self.selected is not None and self.selected not in GENERATOR_OUTPUTS:
            note = controller.tr("fir_generator_read_only")
        elif self.rows and not show_editor:
            note = controller.tr("fir_generator_unknown")
        self.note.set(note)
        editable = show_editor and controller.can_edit() and self.target_selected()
        for widget in self.kind, self.window_choice:
            widget.configure(state="readonly" if editable else "disabled")
        for widget in (*self.entries, self.apply_button):
            widget.configure(state="normal" if editable else "disabled")

    def apply(self):
        if self.apply_button.instate(("disabled",)) or not self.target_selected():
            return
        row = self.active_row()
        if row is None or self.kind.current() < 0:
            return
        try:
            high, low, taps = (variable.get().strip() for variable in self.fields)
            baseline = row.values
            frequencies = tuple(prior if text == displayed else float(text.replace(",", "."))
                                for text, displayed, prior in zip((high, low), self.frequency_texts,
                                                                  (baseline.high_pass_hz, baseline.low_pass_hz)))
            values = FirGeneratorValues(FILTER_TYPES[self.kind.current()], self.window_choice.current(),
                                        *frequencies, int(taps))
            encode_generator(values, row)
        except (ValueError, DspError):
            self.controller.set_status("invalid_fir_generator")
            return
        self.controller.queue_edit((self.selected, "fir_generator_write", FirGeneratorEdit(values, row)))
