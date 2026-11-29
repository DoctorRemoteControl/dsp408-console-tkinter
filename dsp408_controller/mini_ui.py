"""Mini USB readback and the offline preset simulation."""

import tkinter as tk
from tkinter import ttk

from .limiters import RATIO_LABELS
from .mini_simulation import MiniPresetSimulation
from .protocol import CHANNELS, MINI_FIRMWARE
from .tone_ui import SOURCE_KEYS


COLUMNS = {
    "mini_channels": ("channel", "channel_name", "gain_db", "mute", "polarity", "delay_ms", "link_group"),
    "routing_matrix": ("output", "InA", "InB", "InC", "InD"),
    "crossover": ("output", "high_pass", "low_pass"),
    "equalizer": ("output", "band", "filter_mode", "frequency", "q", "gain_db", "bypass", "mini_output_bypass"),
    "gates": ("input", "limiter_threshold", "limiter_attack", "limiter_release", "hold", "bypass"),
    "output_compressors": ("output", "limiter_threshold", "limiter_ratio", "limiter_attack", "limiter_release",
                           "limiter_knee", "bypass"),
    "test_tone": ("test_tone_source", "test_tone_stored_frequency"),
    "presets": ("preset_slot", "mini_directory_name", "mini_occupied"),
}


class MiniSettingsView:
    def __init__(self, controller, *, simulation=False):
        self.controller = controller
        self.state = None
        self.directory = None
        self.window = tk.Toplevel(controller.root)
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())
        body = ttk.Frame(self.window, padding=12)
        body.pack(fill="both", expand=True)
        self.tabs = ttk.Notebook(body, width=min(920, self.window.winfo_screenwidth() - 64))
        self.tabs.pack(fill="both", expand=True)
        self.pages, self.tables = {}, {}
        self.active = tk.StringVar()
        for tab, columns in COLUMNS.items():
            frame = self.pages[tab] = ttk.Frame(self.tabs, padding=6)
            self.tabs.add(frame, text=tab)
            frame.columnconfigure(0, weight=1)
            frame.rowconfigure(1, weight=1)
            if tab == "presets":
                ttk.Label(frame, textvariable=self.active).grid(row=0, column=0, sticky="w", pady=(0, 8))
            tree = self.tables[tab] = ttk.Treeview(frame, columns=columns, show="headings", height=10)
            tree.grid(row=1, column=0, sticky="nsew")
            for col in columns:
                width = 164 if col in ("output", "input", "high_pass", "low_pass", "test_tone_stored_frequency") else 108
                tree.column(col, width=320 if col == "link_group" else width, minwidth=65, anchor="w")
            vertical = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
            horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
            vertical.grid(row=1, column=1, sticky="ns")
            horizontal.grid(row=2, column=0, sticky="ew")
            tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tabs.bind("<<NotebookTabChanged>>", self.read_if_missing)
        footer = ttk.Frame(body)
        footer.pack(fill="x", pady=(8, 0))
        self.refresh = controller.icon_button(footer, "refresh", self.read)
        self.refresh.pack(side="left")
        if simulation:
            controller.label(footer, "mini_simulation_note").pack(side="left", padx=10)
        else:
            ttk.Label(footer, textvariable=controller.status).pack(side="left", padx=10)
            controller.label(footer, "read_only").pack(side="right")

    def available(self):
        c = self.controller
        return c.mode.get() == "USB" and c.firmware.get() in MINI_FIRMWARE and bool(c.settings) and not c.stopped.is_set()

    def can_read(self):
        return self.available() and not self.controller.change_pending and not self.controller.meters_delayed

    def show(self):
        if not self.can_read():
            return
        if self.window.state() == "withdrawn":
            self.tabs.select(self.pages["mini_channels"])
            self.window.deiconify()
            self.read()
        self.window.lift()

    def hide(self):
        if self.window.state() != "withdrawn":
            self.window.withdraw()
        if self.state is not None or self.directory is not None:
            self.state = self.directory = None
            for table in self.tables.values():
                table.delete(*table.get_children())
            self.active.set("")

    def presets_selected(self):
        return self.tabs.select() == str(self.pages["presets"])

    def read_if_missing(self, _event=None):
        missing = self.directory is None if self.presets_selected() else self.state is None
        if missing and self.window.state() != "withdrawn":
            self.read()

    def read(self):
        if self.can_read():
            command = "mini_preset_read" if self.presets_selected() else "mini_settings_read"
            self.controller.queue_edit((0, command, None))

    def update_controls(self):
        self.refresh.configure(state="normal" if self.can_read() else "disabled")

    def change_language(self):
        tr = self.controller.tr
        self.window.title(tr("mini_settings") + " · " + tr("read_only"))
        for tab, columns in COLUMNS.items():
            self.tabs.tab(self.pages[tab], text=tr(tab))
            for col in columns:
                self.tables[tab].heading(col, text=col if col in CHANNELS else tr(col))
        self.render()

    def rows(self, tab, rows):
        tree = self.tables[tab]
        for i, values in enumerate(rows):
            if tree.exists(str(i)):
                tree.item(str(i), values=values)
            else:
                tree.insert("", "end", iid=str(i), values=values)

    def render(self):
        c = self.controller
        tr = c.tr

        def flag(value):
            return tr("enabled" if value else "disabled")

        def unknown(raw):
            return f'{tr("test_tone_unknown")} ({raw})'

        def number(value, digits, raw=None):
            if value is None:
                return "—" if raw is None else unknown(raw)
            return c.format_number(value, digits)

        def crossover(p):
            mode = p.mode or unknown(p.mode_raw)
            hz = unknown(p.frequency_raw) if p.frequency_hz is None else number(p.frequency_hz, 2) + " Hz"
            return f"{mode} · {hz}"

        if self.directory is not None:
            self.active.set(c.format_active_preset(self.directory.active))
            self.rows("presets", ((slot.label, slot.name or "", flag(slot.occupied)) for slot in self.directory.slots))
        state = self.state
        if state is None:
            return
        labels = tuple(f"{ch} · {name}" if name and name != ch else ch for ch, name in zip(CHANNELS, state.names))
        outputs = labels[4:]
        def group_text(i):
            group = state.links[i]
            if group is None:
                return unknown(state.link_words[i])
            if len(group.members) == 1:
                return tr("link_group_independent")
            return tr("link_group_members").format(owner=CHANNELS[group.owner],
                                                   members=", ".join(CHANNELS[j] for j in group.members))

        self.rows("mini_channels", (
            (CHANNELS[i], state.names[i], number(ch.gain_db, 1), flag(ch.muted),
             tr("polarity_inverted" if ch.polarity_inverted else "polarity_normal"), number(ch.delay_ms, 3), group_text(i))
            for i, ch in enumerate(state.channels)
        ))
        self.rows("routing_matrix", ((name, *map(flag, routes)) for name, routes in zip(outputs, state.routes)))
        self.rows("crossover", ((name, crossover(hp), crossover(lp)) for name, (hp, lp) in zip(outputs, state.crossovers)))
        self.rows("equalizer", (
            (name, i, band.filter_type or unknown(band.type_raw), number(band.frequency_hz, 2, band.frequency_raw),
             number(band.q, 2, band.q_raw), number(band.gain_db, 1, band.gain_raw), flag(band.bypassed),
             flag(band.global_bypassed))
            for name, bands in zip(outputs, state.peq) for i, band in enumerate(bands, 1)
        ))

        def time_ms(raw, maximum):
            return raw + 1 if raw < maximum else unknown(raw)

        def threshold(raw, maximum):
            return number(raw / 2 - 90, 1) if raw <= maximum else unknown(raw)

        self.rows("gates", (
            (name, threshold(g.threshold_raw, 180), time_ms(g.attack_raw, 999), time_ms(g.release_raw, 3000),
             time_ms(g.hold_raw, 999), flag(g.threshold_raw == 0) if g.threshold_raw <= 180 else unknown(g.threshold_raw))
            for name, g in zip(labels, state.gates)
        ))
        self.rows("output_compressors", (
            (name, threshold(comp.threshold_raw, 220),
             RATIO_LABELS[comp.ratio] if comp.ratio < len(RATIO_LABELS) else unknown(comp.ratio),
             time_ms(comp.attack_raw, 999), time_ms(comp.release_raw, 3000),
             comp.knee_raw if comp.knee_raw <= 12 else unknown(comp.knee_raw),
             flag(comp.ratio == 0) if comp.ratio < len(RATIO_LABELS) else unknown(comp.ratio))
            for name, comp in zip(outputs, state.compressors)
        ))
        tone = state.tone
        source = tr(SOURCE_KEYS[tone.source_raw]) if tone.source_raw < len(SOURCE_KEYS) else unknown(tone.source_raw)
        hz = tone.frequency_hz
        stored = unknown(tone.sine_selector) if hz is None else number(hz, 0 if int(hz) == hz else 1) + " Hz"
        self.rows("test_tone", [(source, stored)])


class MiniPresetSimulationView(MiniSettingsView):
    def __init__(self, controller):
        super().__init__(controller, simulation=True)
        self.models = {}
        self.firmware = tk.StringVar(value=MINI_FIRMWARE[0])
        self.muted = tk.BooleanVar()
        self.name = tk.StringVar()
        self.confirmed = tk.BooleanVar()
        self.target = None

        form = ttk.Frame(self.pages["presets"])
        form.grid(row=3, column=0, sticky="ew", pady=8)
        self.identities = ttk.Combobox(form, state="readonly", values=MINI_FIRMWARE, textvariable=self.firmware)
        self.identities.grid(row=0, column=0, sticky="w")
        self.identities.bind("<<ComboboxSelected>>", lambda _: self.switch_model())
        self.mute_button = ttk.Checkbutton(form, variable=self.muted, command=self.set_mute)
        self.mute_button.grid(row=0, column=1, sticky="w", padx=8)
        controller.labels.append((self.mute_button, "mini_simulation_mute"))
        self.working = tk.StringVar()
        ttk.Label(form, textvariable=self.working).grid(row=0, column=2, sticky="w")
        controller.label(form, "mini_simulation_name").grid(row=1, column=0, sticky="w")
        self.entry = ttk.Entry(form, textvariable=self.name, width=16)
        self.entry.grid(row=2, column=0, sticky="w")
        self.load_button = ttk.Button(form, command=self.load)
        self.load_button.grid(row=2, column=1, padx=8, sticky="w")
        self.save_button = ttk.Button(form, command=self.store)
        self.save_button.grid(row=2, column=2, sticky="w")
        controller.labels.extend(((self.load_button, "load_preset"), (self.save_button, "store_preset")))
        self.confirm_button = ttk.Checkbutton(form, variable=self.confirmed, command=self.update_controls)
        self.confirm_button.grid(row=3, column=0, columnspan=3, sticky="w", pady=(5, 0))
        self.tables["presets"].configure(selectmode="browse")
        self.tables["presets"].bind("<<TreeviewSelect>>", lambda _: self.select())
        self.name.trace_add("write", lambda *_: self.update_controls())

    def can_read(self):
        return self.controller.worker is None

    def show(self):
        if self.can_read():
            self.tabs.select(self.pages["presets"])
            self.window.deiconify()
            self.read()
            self.window.lift()

    def hide(self):
        super().hide()
        self.target = None

    def switch_model(self):
        self.window.title(self.controller.tr("mini_simulation") + " · " + self.firmware.get())
        table = self.tables["presets"]
        table.selection_remove(*table.selection())
        self.target = None
        self.name.set("")
        self.confirmed.set(False)
        self.read()

    @property
    def model(self):
        firmware = self.firmware.get()
        if firmware not in self.models:
            self.models[firmware] = MiniPresetSimulation(firmware)
        return self.models[firmware]

    def read(self):
        if self.can_read():
            self.directory = self.model.directory()
            self.state = self.model.settings()
            self.render()
            self.select()

    def select(self):
        selection = self.tables["presets"].selection()
        slot = self.directory.slots[int(selection[0])] if selection and self.directory else None
        if self.target != slot:
            self.target = slot
            self.confirmed.set(False)
            name = ""
            if slot and slot.number:
                name = slot.name if slot.occupied else self.directory.active.name
            self.name.set(name)
        self.update_controls()

    def update_controls(self):
        super().update_controls()
        slot = self.target
        can_store = self.can_read() and slot is not None and slot.number > 0
        needs_confirmation = can_store and slot.occupied
        valid = len(self.name.get()) <= 14 and all(32 <= ord(ch) <= 126 for ch in self.name.get())
        self.load_button.configure(state="normal" if self.can_read() and slot and slot.occupied else "disabled")
        self.entry.configure(state="normal" if can_store else "disabled")
        self.save_button.configure(state="normal" if can_store and valid and
                                   (not needs_confirmation or self.confirmed.get()) else "disabled")
        if needs_confirmation:
            old = slot.name or self.controller.tr("mini_unnamed")
            self.confirm_button.configure(text=self.controller.tr("confirm_preset_overwrite").format(slot=f"{slot.label} · {old}"))
            self.confirm_button.grid()
        else:
            self.confirm_button.grid_remove()

    def set_mute(self):
        if self.can_read():
            self.model.set_mute(self.muted.get())
            self.read()

    def load(self):
        if self.can_read() and self.target and self.target.occupied:
            self.model.recall(self.target.number)
            self.confirmed.set(False)
            self.read()

    def store(self):
        if self.can_read() and self.target and not self.save_button.instate(("disabled",)):
            self.model.store(self.target.number, self.name.get(), self.target if self.confirmed.get() else None)
            self.confirmed.set(False)
            self.read()

    def render(self):
        super().render()
        if self.state:
            out = self.state.channels[4]
            self.muted.set(out.muted)
            tr = self.controller.tr
            number = self.controller.format_number
            self.working.set(f"Out1 · {number(out.gain_db, 1)} dB · {number(out.delay_ms, 1)} ms · "
                             + tr(SOURCE_KEYS[self.state.tone.source_raw]))
        self.update_controls()

    def change_language(self):
        super().change_language()
        self.window.title(self.controller.tr("mini_simulation") + " · " + self.firmware.get())
