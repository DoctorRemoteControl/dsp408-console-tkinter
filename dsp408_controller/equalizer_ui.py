"""Tk view for confirmed PEQ bands and one-band edits."""

import tkinter as tk
from dataclasses import dataclass, replace
from tkinter import ttk

from .equalizer import FILTER_TYPES, PeqBand, PeqValues, encode_peq_band, supports_compact_peq
from .protocol import DspError, meter_channel_indices
from .widgets import Combobox


@dataclass(frozen=True)
class PeqEdit:
    band: int
    values: PeqValues
    baseline: PeqBand


FILTER_LABELS = {
    "peak": "Peak", "low-shelf": "Low Shelf", "high-shelf": "High Shelf",
    "lp6": "LP 6 dB", "lp12": "LP 12 dB", "hp6": "HP 6 dB", "hp12": "HP 12 dB",
    "allpass1": "All-pass 1", "allpass2": "All-pass 2",
}
VALUE_COLUMNS = ("frequency", "q", "gain_db", "filter_mode", "bypass")


class EqualizerEditor:
    def __init__(self, controller):
        self.controller = controller
        self.window = tk.Toplevel(controller.root, background="#131b20")
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())

        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.rowconfigure(1, weight=1)
        panel.columnconfigure(1, weight=1)
        controller.label(panel, "channel").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.channel = Combobox(panel, state="readonly")
        self.channel.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.channel.bind("<<ComboboxSelected>>", lambda _event: self.read())
        self.refresh = ttk.Button(panel, command=self.read)
        self.refresh.grid(row=0, column=2, sticky="e")
        controller.labels.append((self.refresh, "refresh"))

        self.table = ttk.Treeview(panel, columns=("band", *VALUE_COLUMNS), show="headings",
                                  height=9, selectmode="browse")
        self.table.grid(row=1, column=0, columnspan=3, sticky="nsew", pady=(10, 8))
        for name, width in zip(("band", *VALUE_COLUMNS), (54, 108, 62, 82, 108, 70)):
            self.table.column(name, width=width, minwidth=width, anchor="w")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.select_band())

        self.form = ttk.Frame(panel)
        self.form.grid(row=2, column=0, columnspan=3, sticky="ew")
        self.variables = tuple(tk.StringVar() for _ in range(3))
        self.inputs = []
        for i, (key, variable) in enumerate(zip(VALUE_COLUMNS, self.variables)):
            controller.label(self.form, key).grid(row=0, column=i, padx=(0, 8), sticky="w")
            entry = ttk.Entry(self.form, textvariable=variable, width=10)
            entry.grid(row=1, column=i, padx=(0, 8), sticky="ew")
            entry.bind("<Return>", lambda _event: self.apply())
            self.inputs.append(entry)
        controller.label(self.form, "filter_mode").grid(row=0, column=3, sticky="w")
        self.filter = Combobox(self.form, values=tuple(FILTER_LABELS.values()), width=13, state="readonly")
        self.filter.grid(row=1, column=3, padx=(0, 8), sticky="ew")
        self.bypassed = tk.BooleanVar()
        self.bypass = ttk.Checkbutton(self.form, variable=self.bypassed)
        self.bypass.grid(row=1, column=4, padx=(0, 8), sticky="w")
        controller.labels.append((self.bypass, "bypass"))
        self.apply_button = ttk.Button(self.form, command=self.apply)
        self.apply_button.grid(row=1, column=5, sticky="e")
        controller.labels.append((self.apply_button, "apply"))
        self.global_bypass_text = tk.StringVar()
        self.global_bypass = ttk.Label(panel, textvariable=self.global_bypass_text, style="Firmware.TLabel")
        self.global_bypass.grid(row=5, column=0, columnspan=3, sticky="w")
        self.global_bypass.grid_remove()
        self.read_only = controller.label(panel, "read_only", "Firmware.TLabel")
        self.read_only.grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Label(panel, textvariable=controller.status, wraplength=480).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(8, 0),
        )
        self.index = -1
        self.slots: tuple[int, ...] = ()
        self.bands: tuple[PeqBand | None, ...] = ()
        self.selected: int | None = None
        self.prefill = ("", "", "")

    def change_language(self):
        self.window.title(self.controller.tr("equalizer"))
        for column in ("band", *VALUE_COLUMNS):
            self.table.heading(column, text=self.controller.tr(column))
        self.render_bands()

    def refresh_channel_labels(self):
        self.slots = meter_channel_indices(self.controller.firmware.get())
        self.channel.configure(values=tuple(self.controller.rows[index].label.get() for index in self.slots))
        if self.index in self.slots:
            self.channel.current(self.slots.index(self.index))

    def selected_channel(self):
        slot = self.channel.current()
        return self.slots[slot] if 0 <= slot < len(self.slots) else -1

    def show(self):
        if not self.controller.can_request_peq():
            return
        self.refresh_channel_labels()
        if self.index < 0:
            self.channel.current(0)
            self.read()
        self.window.deiconify()
        self.window.lift()

    def hide(self):
        self.window.withdraw()
        self.index = -1
        self.bands = ()
        self.selected = None
        self.render_bands()

    def read(self):
        index = self.selected_channel()
        if not self.controller.can_request_peq():
            # An already open Tk dropdown can accept a selection after it is disabled.
            if self.index in self.slots:
                self.channel.current(self.slots.index(self.index))
            return
        if index < 0:
            return
        self.index = index
        self.bands = ()
        self.selected = None
        self.render_bands()
        self.load_draft(None)
        self.controller.queue_edit((index, "peq_read", None))

    def show_bands(self, index: int, bands: tuple[PeqBand | None, ...]):
        if index != self.index:
            return
        self.bands = bands
        self.render_bands()
        self.table.selection_set("0")
        self.select_band()

    def show_readback(self, index: int, band: int, actual: PeqBand | None):
        if index != self.index or not 0 <= band < len(self.bands):
            return
        bands = list(self.bands)
        if actual is not None and actual.global_bypassed is not None:
            bands = [replace(value, global_bypassed=actual.global_bypassed) if value is not None else None
                     for value in bands]
        bands[band] = actual
        self.bands = tuple(bands)
        self.render_bands()
        if band == self.selected:
            self.load_draft(actual)

    def formatted_values(self, band: PeqBand) -> tuple[str, str, str]:
        return tuple(self.controller.format_number(value, digits)
                     for value, digits in ((band.frequency_hz, 2), (band.q, 2), (band.gain_db, 1)))

    def render_bands(self):
        global_bypassed = next((band.global_bypassed for band in self.bands if band is not None), None)
        self.controller._show_cell(self.global_bypass, global_bypassed is not None)
        if global_bypassed is not None:
            state = self.controller.tr("enabled" if global_bypassed else "disabled")
            self.global_bypass_text.set(self.controller.tr("peq_global_bypass").format(state))
        for iid in self.table.get_children():
            if int(iid) >= len(self.bands):
                self.table.delete(iid)
        for i, band in enumerate(self.bands):
            iid = str(i)
            if band is None:
                values = ("—",) * len(VALUE_COLUMNS)
            else:
                values = (*self.formatted_values(band), FILTER_LABELS[band.filter_type],
                          self.controller.tr("enabled" if band.bypassed else "disabled"))
            if self.table.exists(iid):
                self.table.item(iid, values=(i + 1, *values))
            else:
                self.table.insert("", "end", iid=iid, values=(i + 1, *values))

    def select_band(self):
        selection = self.table.selection()
        selected = int(selection[0]) if selection and int(selection[0]) < len(self.bands) else None
        if self.selected != selected:
            self.selected = selected
            self.load_draft(self.bands[selected] if selected is not None else None)
        self.update_controls()

    def load_draft(self, band: PeqBand | None):
        self.prefill = self.formatted_values(band) if band is not None else ("", "", "")
        for variable, initial in zip(self.variables, self.prefill):
            variable.set(initial)
        self.filter.set("" if band is None else FILTER_LABELS[band.filter_type])
        self.bypassed.set(band.bypassed if band is not None else False)

    def update_controls(self):
        controller = self.controller
        ready = self.index >= 0 and controller.can_request_peq()
        self.channel.configure(state="readonly" if ready else "disabled")
        self.refresh.configure(state="normal" if ready else "disabled")
        if controller.mode.get() == "USB":
            self.form.grid_remove()
            self.read_only.grid()
        else:
            self.form.grid()
            self.read_only.grid_remove()
        selected = self.selected
        editable = (ready and self.selected_channel() == self.index and controller.can_edit_peq()
                    and selected is not None and self.bands[selected] is not None)
        state = "normal" if editable else "disabled"
        for widget in (*self.inputs, self.apply_button, self.bypass):
            widget.configure(state=state)
        self.filter.configure(state="readonly" if editable else "disabled")

    def apply(self):
        selected = self.selected
        if (self.apply_button.instate(("disabled",)) or self.selected_channel() != self.index
                or selected is None or self.table.selection() != (str(selected),)):
            return
        band = self.bands[selected]
        try:
            def value(index, original):
                text = self.variables[index].get().strip()
                return original if text == self.prefill[index] else float(text.replace(",", "."))

            filter_type = FILTER_TYPES[self.filter.current()] if self.filter.current() >= 0 else ""
            target = PeqValues(value(0, band.frequency_hz), value(2, band.gain_db), value(1, band.q),
                               filter_type, self.bypassed.get())
            encode_peq_band(target, band, compact=supports_compact_peq(self.controller.firmware.get()))
        except (ValueError, DspError):
            self.controller.set_status("invalid_peq")
            return
        self.controller.queue_edit((self.index, "peq_write", PeqEdit(selected, target, band)))
