"""Tk dialog for the DSP's global test tone."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .tone import SINE_FREQUENCIES_HZ, SINE_SOURCE, TestToneState
from .widgets import Combobox

SOURCE_KEYS = ("test_tone_analog", "test_tone_pink", "test_tone_white", "test_tone_sine")


@dataclass(frozen=True)
class TestToneEdit:
    source: int
    sine_selector: int | None


class TestToneEditor:
    def __init__(self, controller):
        self.controller = controller
        self.confirmed: TestToneState | None = None
        self.frequency_chosen = False
        self.window = tk.Toplevel(controller.root, background="#131b20")
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())

        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        controller.label(panel, "test_tone_source").grid(row=0, column=0, padx=(0, 12), pady=(0, 6), sticky="w")
        self.frequency_label = ttk.Label(panel)
        self.frequency_label.grid(row=1, column=0, padx=(0, 12), sticky="w")
        self.source = Combobox(panel, width=24)
        self.source.grid(row=0, column=1, pady=(0, 6), sticky="ew")
        self.source.bind("<<ComboboxSelected>>", self.select_source)
        self.frequency = Combobox(panel, width=24)
        self.frequency.grid(row=1, column=1, sticky="ew")
        self.frequency.bind("<<ComboboxSelected>>", self.select_frequency)

        self.refresh = ttk.Button(panel, command=self.read)
        self.refresh.grid(row=2, column=0, pady=(10, 0), sticky="w")
        controller.labels.append((self.refresh, "refresh"))
        self.apply_button = ttk.Button(panel, command=self.apply)
        self.apply_button.grid(row=2, column=1, pady=(10, 0), sticky="e")
        controller.labels.append((self.apply_button, "apply"))
        self.read_only_label = controller.label(panel, "read_only")
        self.read_only_label.grid(row=2, column=1, pady=(10, 0), sticky="e")
        ttk.Label(panel, textvariable=controller.status, wraplength=345).grid(
            row=3, column=0, columnspan=2, pady=(6, 0), sticky="w",
        )

    def set_choice(self, widget, index, observed):
        if 0 <= index < len(widget.cget("values")):
            widget.current(index)
        else:
            widget.set("" if observed is None else f'{self.controller.tr("test_tone_unknown")} (0x{observed:04X})')

    def change_language(self):
        source = self.source.current()
        frequency = self.frequency.current()
        self.window.title(self.controller.tr("test_tone"))
        self.source.configure(values=tuple(self.controller.tr(key) for key in SOURCE_KEYS))
        hz_labels = tuple(f"{hz:g} Hz" for hz in SINE_FREQUENCIES_HZ)
        if self.controller.language:
            hz_labels = tuple(label.replace(".", ",") for label in hz_labels)
        self.frequency.configure(values=hz_labels)
        self.set_choice(self.source, source, self.confirmed.source_raw if self.confirmed else None)
        self.set_choice(self.frequency, frequency, self.confirmed.sine_selector if self.confirmed else None)

    def show(self):
        if not self.controller.can_request_test_tone():
            return
        if self.window.state() == "withdrawn":
            self.window.deiconify()
            self.read()
        self.window.lift()

    def hide(self):
        self.window.withdraw()
        self.set_state(None)

    def read(self):
        if self.window.state() != "withdrawn" and self.controller.can_request_test_tone():
            self.set_state(None)
            self.controller.queue_edit((0, "test_tone_read", None))

    def show_state(self, state):
        if self.window.state() != "withdrawn":
            self.set_state(state)

    def set_state(self, state: TestToneState | None):
        self.confirmed = state
        self.frequency_chosen = False
        source = state.source_raw if state else None
        self.set_choice(self.source, source if source is not None else -1, source)
        self.show_frequency()

    def show_frequency(self):
        selector = self.confirmed.sine_selector if self.confirmed else None
        self.set_choice(self.frequency, selector if selector is not None else -1, selector)

    def select_source(self, _event=None):
        if self.source.current() != SINE_SOURCE:
            self.frequency_chosen = False
            self.show_frequency()
        self.update_controls()

    def select_frequency(self, _event=None):
        self.frequency_chosen = True

    def update_controls(self):
        ready = self.controller.can_request_test_tone()
        read_only = self.controller.test_tone_read_only()
        editable = ready and not read_only and self.confirmed is not None
        source = self.source.current()
        frequency_key = "test_tone_stored_frequency" if read_only else "test_tone_frequency"
        self.frequency_label.configure(text=self.controller.tr(frequency_key))
        self.refresh.configure(state="normal" if ready else "disabled")
        self.source.configure(state="readonly" if editable else "disabled")
        self.frequency.configure(state="readonly" if editable and source == SINE_SOURCE else "disabled")
        self.apply_button.configure(state="normal" if editable and source >= 0 else "disabled")
        if read_only:
            self.apply_button.grid_remove()
            self.read_only_label.grid()
        else:
            self.read_only_label.grid_remove()
            self.apply_button.grid()

    def apply(self):
        if self.controller.test_tone_read_only() or self.apply_button.instate(("disabled",)):
            return
        source = self.source.current()
        selector = self.frequency.current() if source == SINE_SOURCE and self.frequency_chosen else None
        self.confirmed = None
        self.controller.queue_edit((0, "test_tone_write", TestToneEdit(source, selector)))
