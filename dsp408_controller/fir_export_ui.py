"""Tk FIR coefficient export dialog."""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from .fir_coefficients import FIRST_TAP, save_coefficients
from .protocol import CHANNELS, FIR_FIRMWARE, DspError
from .widgets import Combobox

EXPORT_CHANNELS = tuple(FIRST_TAP)


class FirExportDialog:
    def __init__(self, controller):
        self.controller = controller
        self.window = tk.Toplevel(controller.root, background="#131b20")
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())

        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        description = controller.label(panel, "fir_export_description")
        description.configure(wraplength=430)
        description.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        controller.label(panel, "channel").grid(row=1, column=0, sticky="w", padx=(0, 10))
        self.channel = Combobox(panel, state="readonly", width=22)
        self.channel.grid(row=1, column=1, sticky="ew", padx=(0, 10))
        self.export_button = ttk.Button(panel, command=self.read)
        self.export_button.grid(row=1, column=2, sticky="e")
        controller.labels.append((self.export_button, "fir_export_action"))
        self.channel.bind("<Return>", lambda _event: self.read())
        ttk.Label(panel, textvariable=controller.status, wraplength=430).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(8, 0),
        )

    def available(self):
        return (self.controller.firmware.get() == FIR_FIRMWARE and self.controller.mode.get() == "LAN"
                and self.controller.channel_controls())

    def change_language(self):
        self.window.title(self.controller.tr("fir_export"))

    def refresh_labels(self):
        selected = max(0, self.channel.current())
        self.channel.configure(values=tuple(self.controller.rows[index].label.get() for index in EXPORT_CHANNELS))
        self.channel.current(selected)

    def show(self):
        if self.available() and self.controller.can_request_settings():
            self.refresh_labels()
            self.window.deiconify()
            self.window.lift()
            self.channel.focus_set()

    def hide(self):
        self.window.withdraw()

    def read(self):
        if not self.available() or not self.controller.can_request_settings() or self.window.state() == "withdrawn":
            return
        selection = self.channel.current()
        if selection >= 0:
            self.controller.queue_edit((EXPORT_CHANNELS[selection], "fir_export", None))

    def update_controls(self):
        ready = self.available() and self.controller.can_request_settings()
        self.channel.configure(state="readonly" if ready else "disabled")
        self.export_button.configure(state="normal" if ready else "disabled")

    def finish(self, index, coefficients):
        controller = self.controller
        if self.window.state() == "withdrawn":
            controller.set_status("fir_export_cancelled")
            return
        controller.set_status("fir_export_choose_file", CHANNELS[index])
        try:
            selected = filedialog.asksaveasfilename(
                parent=self.window, title=controller.tr("fir_export_save_title"),
                initialfile=f"DSP408-{CHANNELS[index]}-FIR-512.txt", defaultextension=".txt",
                filetypes=[(controller.tr("fir_export_text_file"), "*.txt")],
            )
            if controller.stopped.is_set():
                return
            if not selected:
                controller.set_status("fir_export_cancelled")
                return
            path = Path(selected)
            save_coefficients(path, coefficients)
        except (DspError, OSError, tk.TclError):
            if not controller.stopped.is_set():
                controller.set_status("fir_export_save_failed")
            return
        controller.set_status("fir_export_saved", path.name)
