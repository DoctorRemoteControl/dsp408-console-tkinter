"""Tk routing matrix view for the physical channel roster."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

from .protocol import CHANNELS, FIRST_OUTPUT, DspError
from .routing import MatrixRow, matrix_gain_word, matrix_input_count, supports_compact_matrix
from .widgets import Combobox


@dataclass(frozen=True)
class MatrixEdit:
    baseline: MatrixRow
    value: int | float
    input_index: int | None = None


class RoutingEditor:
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
        inputs = CHANNELS[:FIRST_OUTPUT]
        self.table = ttk.Treeview(panel, columns=("output", *inputs), show="headings", height=8, selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew")
        self.table.column("output", width=150, minwidth=110, anchor="w")
        for name in inputs:
            self.table.heading(name, text=name)
            self.table.column(name, width=105, minwidth=85, anchor="w")
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.select_output())

        self.form = ttk.Frame(panel)
        self.form.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.selected_label = tk.StringVar()
        ttk.Label(self.form, textvariable=self.selected_label, style="Heading.TLabel").grid(
            row=0, column=0, columnspan=6, sticky="w", pady=(0, 6),
        )
        controller.label(self.form, "route").grid(row=1, column=0, padx=(0, 8), sticky="w")
        self.route_values = tuple(tk.BooleanVar() for _ in inputs)
        self.route_buttons = []
        for index, (name, variable) in enumerate(zip(inputs, self.route_values), 1):
            button = ttk.Checkbutton(self.form, text=name, variable=variable)
            button.grid(row=1, column=index, sticky="w", padx=(0, 8))
            self.route_buttons.append(button)
        self.route_apply = self.add_apply(1, self.apply_route)

        controller.label(self.form, "matrix_gain").grid(row=2, column=0, padx=(0, 8), pady=(6, 0), sticky="w")
        self.input = Combobox(self.form, values=inputs, width=6, state="readonly")
        self.input.grid(row=2, column=1, sticky="w", padx=(0, 8), pady=(6, 0))
        self.input.current(0)
        self.input.bind("<<ComboboxSelected>>", lambda _event: self.select_input())
        self.gain = tk.StringVar()
        self.gain_entry = ttk.Entry(self.form, textvariable=self.gain, width=9)
        self.gain_entry.grid(row=2, column=2, columnspan=2, sticky="w", padx=(0, 8), pady=(6, 0))
        self.gain_entry.bind("<Return>", lambda _event: self.apply_gain())
        self.gain_apply = self.add_apply(2, self.apply_gain)
        self.read_only = controller.label(panel, "read_only", "Firmware.TLabel")
        self.read_only.grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Label(panel, textvariable=controller.status, wraplength=540).grid(
            row=4, column=0, sticky="w", pady=(8, 0),
        )
        self.invalid_rows = controller.label(panel, "matrix_invalid_rows", "Firmware.TLabel")
        self.invalid_rows.grid(row=5, column=0, sticky="w", pady=(4, 0))
        self.invalid_rows.grid_remove()
        self.rows: tuple[MatrixRow | None, ...] = ()
        self.output: int | None = None
        self.gain_input = 0
        self.input_count = FIRST_OUTPUT

    def add_apply(self, row, command):
        button = ttk.Button(self.form, command=command)
        button.grid(row=row, column=5, sticky="e", pady=(4, 0))
        self.controller.labels.append((button, "apply"))
        return button

    def change_language(self):
        self.window.title(self.controller.tr("routing_matrix"))
        self.table.heading("output", text=self.controller.tr("output"))
        self.render_rows()

    def show(self):
        if not self.controller.can_request_matrix():
            return
        self.input_count = matrix_input_count(self.controller.firmware.get())
        inputs = CHANNELS[:self.input_count]
        self.table.configure(displaycolumns=("output", *inputs))
        self.input.configure(values=inputs)
        if self.gain_input >= self.input_count:
            self.gain_input = 0
        self.input.current(self.gain_input)
        for index, button in enumerate(self.route_buttons):
            self.controller._show_cell(button, index < self.input_count)
        if self.window.state() == "withdrawn":
            self.window.deiconify()
            self.read()
        self.window.lift()

    def hide(self):
        self.window.withdraw()
        if self.rows:
            self.clear_rows()

    def clear_rows(self):
        self.rows = ()
        self.output = None
        self.render_rows()
        self.load_row()

    def read(self):
        if self.window.state() == "withdrawn" or not self.controller.can_request_matrix():
            return
        self.clear_rows()
        self.controller.queue_edit((FIRST_OUTPUT, "matrix_read", None))

    def show_rows(self, rows):
        if self.window.state() == "withdrawn":
            return
        self.rows = rows
        self.render_rows()
        first = next((i for i, row in enumerate(rows, FIRST_OUTPUT) if row is not None), None)
        if first is not None:
            self.table.selection_set(str(first))
            self.select_output()

    def show_readback(self, index, edit, status, actual):
        if not self.rows:
            return
        rows = list(self.rows)
        rows[index - FIRST_OUTPUT] = actual
        self.rows = tuple(rows)
        self.render_rows()
        if self.output == index:
            if status != "verified":
                self.load_row()
            elif edit.input_index is None:
                self.load_route(actual)
            elif edit.input_index == self.gain_input:
                self.load_gain(actual)

    def render_rows(self):
        show_invalid = supports_compact_matrix(self.controller.firmware.get()) and any(row is None for row in self.rows)
        self.controller._show_cell(self.invalid_rows, show_invalid)
        if not self.rows:
            self.table.delete(*self.table.get_children())
            return
        for index, row in enumerate(self.rows, FIRST_OUTPUT):
            if row is None:
                cells = ("—",) * self.input_count
            else:
                cells = tuple(
                    f"{self.controller.tr('enabled' if row.routes_input(input_index) else 'disabled')} · "
                    f"{self.controller.format_db(gain, 1)}"
                    for input_index, gain in enumerate(row.gains_db)
                )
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

    def load_row(self):
        row = self.active_row()
        self.selected_label.set("" if self.output is None else self.controller.rows[self.output].label.get())
        self.load_route(row)
        self.load_gain(row)

    def load_route(self, row):
        for index, variable in enumerate(self.route_values):
            variable.set(row is not None and row.routes_input(index))

    def load_gain(self, row):
        value = "" if row is None else self.controller.format_number(row.gains_db[self.gain_input], 1)
        self.gain.set(value)

    def select_input(self):
        if not self.controller.can_edit_matrix():
            self.input.current(self.gain_input)
        elif 0 <= self.input.current() < self.input_count:
            self.gain_input = self.input.current()
            self.load_gain(self.active_row())
        self.update_controls()

    def update_controls(self):
        controller = self.controller
        self.refresh.configure(state="normal" if controller.can_request_matrix() else "disabled")
        if controller.mode.get() == "USB":
            self.form.grid_remove()
            self.read_only.grid()
        else:
            self.form.grid()
            self.read_only.grid_remove()
        enabled = controller.can_edit_matrix() and self.active_row() is not None and self.target_selected()
        for widget in (*self.route_buttons, self.route_apply, self.gain_entry):
            widget.configure(state="normal" if enabled else "disabled")
        self.input.configure(state="readonly" if enabled else "disabled")
        gain_enabled = enabled and self.input.current() == self.gain_input
        self.gain_apply.configure(state="normal" if gain_enabled else "disabled")

    def target_selected(self):
        return self.output is not None and self.table.selection() == (str(self.output),)

    def apply_route(self):
        if self.route_apply.instate(("disabled",)) or not self.target_selected():
            return
        mask = sum(1 << index for index, variable in enumerate(self.route_values[:self.input_count]) if variable.get())
        self.controller.queue_edit((self.output, "matrix_write", MatrixEdit(self.active_row(), mask)))

    def apply_gain(self):
        if (self.gain_apply.instate(("disabled",)) or not self.target_selected()
                or self.input.current() != self.gain_input):
            return
        try:
            db = float(self.gain.get().strip().replace(",", "."))
            matrix_gain_word(self.controller.firmware.get(), db)
        except (ValueError, DspError):
            self.controller.set_status("invalid_matrix_gain")
            return
        self.controller.queue_edit((self.output, "matrix_write", MatrixEdit(self.active_row(), db, self.gain_input)))
