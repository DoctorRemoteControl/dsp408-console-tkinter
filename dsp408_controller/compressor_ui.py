"""Tk compressor view for the channels supported by the connected model."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .compressors import (
    COMPRESSOR_TYPES, CompressorState, CompressorValues, compressor_indices, encode_compressor,
)
from .limiters import RATIO_LABELS
from .protocol import FIR_FIRMWARE, DspError
from .widgets import Combobox

NUMERIC_FIELDS = ("limiter_threshold", "limiter_attack", "limiter_release", "limiter_knee", "frequency")
BASE_COLUMNS = ("channel", "limiter_threshold", "limiter_ratio", "limiter_attack", "limiter_release", "limiter_knee")
FIR_COLUMNS = (*BASE_COLUMNS, "frequency", "compressor_type")


@dataclass(frozen=True)
class CompressorEdit:
    values: CompressorValues
    baseline: CompressorState


class CompressorEditor:
    def __init__(self, controller):
        self.controller = controller
        self.rows: tuple[CompressorState | None, ...] = ()
        self.selected: int | None = None
        self.shown_frequency = ""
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
        self.table = ttk.Treeview(panel, columns=FIR_COLUMNS, show="headings", height=8, selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew")
        for column, width in zip(FIR_COLUMNS, (128, 114, 88, 100, 100, 86, 115, 65)):
            self.table.column(column, width=width, minwidth=width, anchor="w")
        self.table.bind("<<TreeviewSelect>>", self.select_channel)

        self.form = ttk.Frame(panel)
        self.form.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.selected_label = tk.StringVar()
        ttk.Label(self.form, textvariable=self.selected_label, style="Heading.TLabel").grid(
            row=0, column=0, columnspan=8, sticky="w", pady=(0, 6),
        )
        self.fields = tuple(tk.StringVar() for _ in NUMERIC_FIELDS)
        self.threshold, self.attack, self.release, self.knee, self.frequency = self.fields
        self.entries = []
        for column, name, value in zip((0, 2, 3, 4, 5), NUMERIC_FIELDS, self.fields):
            label = controller.label(self.form, name)
            label.grid(row=1, column=column, sticky="w", padx=(0, 8))
            if name == "frequency":
                self.frequency_label = label
            widget = ttk.Entry(self.form, textvariable=value, width=9)
            widget.grid(row=2, column=column, sticky="w", padx=(0, 8))
            widget.bind("<Return>", lambda _event: self.apply())
            self.entries.append(widget)
        controller.label(self.form, "limiter_ratio").grid(row=1, column=1, sticky="w")
        self.ratio = Combobox(self.form, values=RATIO_LABELS, state="readonly", width=8)
        self.ratio.grid(row=2, column=1, sticky="w", padx=(0, 8))
        self.type_label = controller.label(self.form, "compressor_type")
        self.type_label.grid(row=1, column=6, sticky="w")
        self.type_field = Combobox(self.form, values=COMPRESSOR_TYPES, state="readonly", width=8)
        self.type_field.grid(row=2, column=6, sticky="w", padx=(0, 8))
        self.apply_button = ttk.Button(self.form, command=self.apply)
        self.apply_button.grid(row=2, column=7, sticky="e")
        controller.labels.append((self.apply_button, "apply"))
        self.note = tk.StringVar()
        ttk.Label(panel, textvariable=self.note, wraplength=610).grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Label(panel, textvariable=controller.status, wraplength=610).grid(row=4, column=0, sticky="w", pady=(4, 0))

    def is_fir(self):
        return self.controller.firmware.get() == FIR_FIRMWARE

    def title(self):
        return self.controller.tr("input_compressors" if self.is_fir() else "output_compressors")

    def change_language(self):
        for column in FIR_COLUMNS:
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
        self.selected = None
        self.table.delete(*self.table.get_children())
        self.load_row()

    def read(self):
        if self.window.state() == "withdrawn" or not self.controller.can_request_dynamics():
            return
        self.clear()
        index = compressor_indices(self.controller.firmware.get()).start
        self.controller.queue_edit((index, "compressor_read", None))

    def show_rows(self, rows):
        if self.window.state() == "withdrawn":
            return
        self.rows = rows
        indices = compressor_indices(self.controller.firmware.get())
        self.table.configure(height=len(indices), displaycolumns=FIR_COLUMNS if self.is_fir() else BASE_COLUMNS)
        self.render_rows()
        first = next((index for index, row in zip(indices, rows) if row is not None), indices.start)
        self.table.selection_set(str(first))
        self.select_channel()

    def show_readback(self, index, actual):
        if not self.rows:
            return
        relative = index - compressor_indices(self.controller.firmware.get()).start
        self.rows = (*self.rows[:relative], actual, *self.rows[relative + 1:])
        self.render_rows()
        if index == self.selected:
            self.load_row()

    def render_rows(self):
        controller = self.controller
        indices = compressor_indices(controller.firmware.get())
        for index, row in zip(indices, self.rows):
            cells = ("—",) * 7
            if row is not None:
                value = row.values
                ratio = RATIO_LABELS[value.ratio] if value.ratio < len(RATIO_LABELS) else value.ratio
                type_name = "—" if value.type_index is None else value.type_index
                if value.type_index is not None and value.type_index < len(COMPRESSOR_TYPES):
                    type_name = COMPRESSOR_TYPES[value.type_index]
                hz = "—" if value.frequency_hz is None else controller.format_number(value.frequency_hz, 2)
                cells = (controller.format_db(value.threshold_db, 1), ratio, value.attack_ms,
                         value.release_ms, value.knee_db, hz, type_name)
            fields = (controller.rows[index].label.get(), *cells)
            if self.table.exists(str(index)):
                self.table.item(str(index), values=fields)
            else:
                self.table.insert("", "end", iid=str(index), values=fields)

    def select_channel(self, _event=None):
        selection = self.table.selection()
        index = int(selection[0]) if selection and self.rows else None
        if index != self.selected:
            self.selected = index
            self.load_row()
        self.update_controls()

    def active_row(self) -> CompressorState | None:
        if self.selected is None or not self.rows:
            return None
        return self.rows[self.selected - compressor_indices(self.controller.firmware.get()).start]

    def target_selected(self):
        return self.selected is not None and self.table.selection() == (str(self.selected),)

    def load_row(self):
        self.selected_label.set("" if self.selected is None else self.controller.rows[self.selected].label.get())
        row = self.active_row()
        texts = ("",) * 5
        self.ratio.set("")
        self.type_field.set("")
        if row is not None:
            values = row.values
            hz = "" if values.frequency_hz is None else self.controller.format_number(values.frequency_hz, 2)
            texts = (self.controller.format_number(values.threshold_db, 1), str(values.attack_ms),
                     str(values.release_ms), str(values.knee_db), hz)
            if values.ratio < len(RATIO_LABELS):
                self.ratio.current(values.ratio)
            if values.type_index is not None and values.type_index < len(COMPRESSOR_TYPES):
                self.type_field.current(values.type_index)
        self.shown_frequency = texts[-1]
        for field, text in zip(self.fields, texts):
            field.set(text)

    def update_controls(self):
        controller = self.controller
        read_only = controller.dynamics_read_only()
        row = self.active_row()
        self.window.title(self.title())
        self.refresh.configure(state="normal" if controller.can_request_dynamics() else "disabled")
        fir_widgets = (self.frequency_label, self.entries[-1], self.type_label, self.type_field)
        for widget in fir_widgets:
            if self.is_fir():
                widget.grid()
            else:
                widget.grid_remove()
        if row is not None and row.writable and not read_only:
            self.form.grid()
        else:
            self.form.grid_remove()
        self.note.set(controller.tr("read_only") if read_only else
                      controller.tr("compressor_unavailable") if row is None and self.rows else
                      controller.tr("limiter_outside_range") if row is not None and not row.writable else "")
        editable = controller.can_edit_dynamics() and self.target_selected() and row is not None and row.writable
        for widget in (*self.entries, self.apply_button):
            widget.configure(state="normal" if editable else "disabled")
        self.ratio.configure(state="readonly" if editable else "disabled")
        self.type_field.configure(state="readonly" if editable and self.is_fir() else "disabled")

    def apply(self):
        if self.apply_button.instate(("disabled",)) or not self.target_selected():
            return
        baseline = self.active_row()
        if baseline is None:
            return
        try:
            threshold, attack, release, knee, freq = (field.get().strip() for field in self.fields)
            hz, type_index = None, None
            if self.is_fir():
                hz = baseline.values.frequency_hz if freq == self.shown_frequency else float(freq.replace(",", "."))
                type_index = self.type_field.current()
            values = CompressorValues(float(threshold.replace(",", ".")), self.ratio.current(),
                                      int(attack), int(release), int(knee), hz, type_index)
            encode_compressor(self.controller.firmware.get(), values, baseline)
        except (ValueError, DspError):
            self.controller.set_status("invalid_compressor")
            return
        self.controller.queue_edit((self.selected, "compressor_write", CompressorEdit(values, baseline)))
