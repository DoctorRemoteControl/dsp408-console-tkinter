"""Headless display smoke test. Run with xvfb-run -a python3 -m tests.gui_smoke."""

import tkinter as tk
from contextlib import nullcontext
from gc import collect
from struct import pack
from threading import Event
from tkinter import font, ttk
from time import monotonic, sleep
from unittest.mock import patch

from dsp408_controller.links import HidLink, UsbDevice
from dsp408_controller.protocol import CHANNELS, FIR_FIRMWARE
from dsp408_controller.ui import ControllerWindow
from tests.test_compact_dynamics import fixture as compact_dynamics_fixture, words as dynamics_words
from tests.test_compact_meters import set_unlinked_crossovers
from tests.test_link_groups import FIR_VERSIONS, set_classic_link_groups, set_compact_link_groups, set_fir_link_groups
from tests.test_mini_settings import mini_usb
from tests.test_session import LoopbackDsp, SimulatedUsb, set_unlinked_fir_crossovers
from tests.test_tone import tone_fixture
from tests.test_v0104p_readback import FIRMWARE as V0104P, populate_v0104p_configuration


def wait(root, condition):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        root.update()
        if condition():
            return
        sleep(0.01)
    raise AssertionError("GUI did not reach the expected state")


def check_language_switch_with_empty_choices():
    root = tk.Tk()
    app = None
    try:
        app = ControllerWindow(root)
        assert app.editor.polarity.get() == ""
        app.language_choice.set("Deutsch")
        app.change_language()
        assert app.editor.polarity.get() == ""
        app.editor.polarity.current(1)
        app.language_choice.set("English")
        app.change_language()
        assert app.editor.polarity.get() == "Inverted"
    finally:
        if app is not None:
            root.after_cancel(app.poll_after)
        root.destroy()


@patch("dsp408_controller.ui.list_usb_devices", return_value=[])
def check_action_icons(_devices):
    sizes = []
    for scaling in (1.33, 2.66):
        root = tk.Tk()
        original_scaling = root.tk.call("tk", "scaling")
        root.tk.call("tk", "scaling", scaling)
        app = ControllerWindow(root)
        try:
            app.mode.set("USB")
            app.change_mode()
            root.update()
            refresh = app.refresh_button
            for button in (refresh, app.equalizer.refresh, app.routing.refresh, app.gates.refresh,
                           app.compressors.refresh, app.limiters.refresh, app.fir_generator.refresh,
                           app.presets.refresh, app.test_tone.refresh):
                assert button.cget("image"), "Refresh action is missing its icon"
                assert str(button.cget("compound")) == "image"
                assert button.cget("text") == "Refresh"
            image = root.tk.splitlist(refresh.cget("image"))[0]
            sizes.append(int(root.tk.call("image", "width", image)))
            for button in (app.editor_button, app.eq_button, app.routing_button):
                assert button.cget("image") and str(button.cget("compound")) == "left"
            assert app.eq_button.cget("text") == "Parametric EQ"
            app.language_choice.set("Deutsch")
            app.change_language()
            assert app.routing_button.cget("text") == "Routing-Matrix"
            assert app.equalizer.refresh.cget("text") == "Aktualisieren"
            crossover, = app.editor.filters.grid_slaves(row=0, column=0)
            assert crossover.cget("image") and str(crossover.cget("compound")) == "left"
            assert crossover.cget("text") == "Frequenzweiche"
            refresh.focus_force()
            wait(root, lambda: any(child.winfo_viewable() for child in refresh.winfo_children()))
            tooltip, = refresh.winfo_children()
            hint, = tooltip.winfo_children()
            assert hint.cget("text") == "Aktualisieren"
            app.set_status("disconnected")
            refresh.event_generate("<Key-space>")
            wait(root, lambda: app.status_code[0] != "disconnected")
            app.mode_box.focus_force()
            wait(root, lambda: not refresh.winfo_children())
        finally:
            root.after_cancel(app.poll_after)
            root.tk.call("tk", "scaling", original_scaling)
            root.destroy()
    assert sizes[1] > sizes[0], "Toolbar icons must follow Tk's display scaling"


def check_lan_connection():
    with LoopbackDsp("DSP408 V0104") as peer:
        peer.dsp.active_slot = 20
        peer.dsp.config_overrides = {
            2: b"Main Floor".ljust(14, b" "), 1304: b"Sub West", 296: b"Center  ",
            150: pack("<HH", 0x8000, 6), 1300: pack("<H", 65280),
            654: pack("<H", 1), 1398: pack("<H", 220),
        }
        peer.dsp.meter_overrides = {3: bytes.fromhex("35 3f 3c 35 3f 3b"), 36: b"\x01\x80"}
        root = tk.Tk()
        try:
            app = ControllerWindow(root)
            assert len(app.rows) == len(CHANNELS) == 12
            app.language_choice.set("Deutsch")
            app.change_language()
            assert app.connect_button.cget("text") == "Verbinden"
            app.mode.set("USB")
            app.change_mode()
            assert app.refresh_button.winfo_manager() == "grid"
            assert app.rows[11].apply_button.instate(("disabled",))
            assert app.rows[11].mute_button.instate(("disabled",))
            app.mode.set("LAN")
            app.change_mode()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, lambda: app.firmware.get() == "DSP408 V0104")
            assert app.editor_button.winfo_manager() == "grid"
            assert app.test_tone_button.winfo_manager() == "grid"
            assert app.rows[0].level.get() == "-6,02 dB"
            assert app.rows[1].flags.get() == "CLIP"
            assert app.rows[2].flags.get() == "CLIP?"
            assert app.rows[4].flags.get() == "LIM"
            assert app.rows[11].flags.get() == ""
            assert app.rows[11].gain.get() == "-6,0 dB"
            assert app.rows[11].mute.get() == "Stumm"
            assert app.rows[11].label.get() == "Out8 · Sub West"
            assert app.rows[2].label.get() == "InC · Center"
            assert app.rows[0].label.get() == "InA"
            preset_text = "Aktives Preset · U20 · Main Floor"
            assert app.preset_text.get() == preset_text
            assert app.rows[0].delay.get() == "0,063 ms"
            assert app.rows[0].polarity.get() == "Invertiert"
            assert app.rows[10].delay.get() == "680,000 ms"
            assert app.rows[10].polarity.get() == "Normal"
            app.editor_button.invoke()
            assert app.editor.filters.winfo_manager() == "grid"
            assert app.editor.delay_var.get() == "0,0625"
            app.editor.hide()
            app.language_choice.set("English")
            app.change_language()
            assert app.preset_text.get() == "Active preset · U20 · Main Floor"
            assert app.rows[0].delay.get() == "0.063 ms"
            assert app.rows[0].polarity.get() == "Inverted"
            app.language_choice.set("Deutsch")
            app.change_language()
            width, height = root.minsize()
            root.geometry(f"{width}x{height}")
            root.update()
            last = app.rows[11].mute_button
            last_bottom = last.winfo_rooty() + last.winfo_height()
            name_widget = last.master.grid_slaves(row=int(last.grid_info()["row"]), column=0)[0]
            label_font = font.Font(root=root, font=ttk.Style(root).lookup("Channel.TLabel", "font"))
            assert label_font.measure("Out8 · WWWWWWWW") <= name_widget.winfo_width()
            value_font = font.Font(root=root, font=ttk.Style(root).lookup("Panel.TLabel", "font"))
            for column, value in ((7, "680,000 ms"), (8, "Invertiert")):
                cell = last.master.grid_slaves(row=int(last.grid_info()["row"]), column=column)[0]
                assert value_font.measure(value) <= cell.winfo_width()
            assert last_bottom < app.mode_note.winfo_rooty(), "Out8 is clipped at the minimum window size"
            out8 = app.rows[11]
            out8.gain_input.set("-9,04")
            poll_count = peer.dsp.requests.count((0x40, ()))
            wait(root, lambda: peer.dsp.requests.count((0x40, ())) > poll_count)
            assert out8.gain_input.get() == "-9,04"
            out8.apply_button.invoke()
            assert out8.gain.get() == "-6,0 dB"
            wait(root, lambda: out8.gain.get() == "-9,0 dB")
            assert out8.gain_input.get() == "-9,0"
            assert "Änderung bestätigt" in app.status.get()
            out8.gain_input.set("-8,00")
            saved_status = app.status.get()
            gate = Event()
            peer.reply_gates[(0x40, ())] = gate
            try:
                with patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08):
                    wait(root, lambda: app.meters_delayed)
                    assert app.rows[0].level.get() == "—"
                    assert "Warte auf frische Pegel" in app.mode_note.cget("text")
                    assert out8.apply_button.instate(("disabled",))
                    assert not app.connect_button.instate(("disabled",))
                    assert out8.gain.get() == "-9,0 dB"
                    assert out8.gain_input.get() == "-8,00"
                    assert app.status.get() == saved_status
                    assert app.preset_text.get() == preset_text
                    assert app.rows[0].delay.get() == "0,063 ms"
                    assert app.rows[0].polarity.get() == "Invertiert"
                    gate.set()
                    wait(root, lambda: not app.meters_delayed and app.rows[0].level.get() == "-6,02 dB")
            finally:
                gate.set()
            assert out8.gain_input.get() == "-8,00"
            assert app.status.get() == saved_status
            assert not out8.apply_button.instate(("disabled",))
            out8.mute_button.invoke()
            wait(root, lambda: out8.mute.get() == "Offen")
            assert peer.dsp.requests.count((0x34, (11, 190, 0))) == 1
            assert peer.dsp.requests.count((0x35, (11, 0))) == 1
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert app.rows[0].level.get() == "—"
            assert app.rows[0].delay.get() == "—"
            assert app.rows[0].polarity.get() == "—"
            assert app.rows[11].label.get() == "Out8"
            assert app.connect_button.cget("text") == "Verbinden"
            assert app.preset_text.get() == ""
            assert app.preset_label.winfo_manager() == ""
            peer.dsp.config_overrides.clear()
            peer.dsp.active_slot = 0
            app.connect_button.invoke()
            wait(root, lambda: app.firmware.get() == "DSP408 V0104")
            assert app.rows[11].label.get() == "Out8"
            assert app.preset_text.get() == "Aktives Preset · F00"
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_mini_preset_simulation():
    root = tk.Tk()
    app = ControllerWindow(root)
    try:
        app.simulation_button.invoke()
        view = app.simulation_view
        tree = view.tables["presets"]

        def select(slot):
            tree.selection_set(str(slot))
            root.update()

        for index, language in enumerate(("English", "Deutsch")):
            app.language_choice.set(language)
            app.change_language()
            view.identities.current(index)
            view.identities.event_generate("<<ComboboxSelected>>")
            root.update()
            assert len(tree.get_children()) == 31
            assert "Unsaved Live" in view.active.get() and "U07" in view.active.get()
            select(1)
            view.load_button.invoke()
            view.mute_button.invoke()
            select(2)
            assert view.load_button.instate(("disabled",))
            assert "Stale Old U02!" in tree.item("2", "values")
            view.name.set("Bühne € – Über")
            view.save_button.invoke()
            assert "U02" in view.active.get() and "Bühne € – Über" in view.active.get()
            select(0)
            assert view.save_button.instate(("disabled",))
            view.load_button.invoke()
            assert not view.muted.get()
            select(2)
            view.load_button.invoke()
            assert "Bühne € – Über" in view.confirm_button.cget("text")
            assert view.muted.get() and "1" in view.working.get() and "Analog" in view.working.get()
            assert view.tables["mini_channels"].item("4", "values")[3] == app.tr("enabled")
            select(30)
            assert view.save_button.instate(("disabled",))
            assert "U30 · Syn U30 recall" in view.confirm_button.cget("text")
            view.name.set("")
            view.confirm_button.invoke()
            view.save_button.invoke()
            assert view.active.get().endswith("U30") and not view.confirmed.get()
            assert not view.load_button.instate(("disabled",))
        assert app.worker is None
    finally:
        root.after_cancel(app.poll_after)
        root.destroy()


def check_mini_meter_view():
    firmware = "4x4MINIPRO V010"
    usb = mini_usb(firmware)
    usb.dsp.config_overrides[170] = b"\x01"
    usb.dsp.meter_overrides = {0: bytes.fromhex("00 08 00"), 24: bytes((1, 2, 1))}
    device = UsbDevice("/dev/hidraw99", "Simulated Mini Pro", True)
    with patch("dsp408_controller.ui.list_usb_devices", return_value=[device]), \
         patch("dsp408_controller.ui.HidLink.open", return_value=nullcontext(usb)):
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.mode.set("USB")
            app.change_mode()
            app.connect_button.invoke()
            wait(root, lambda: app.firmware.get() == firmware)
            assert app.mini_status.cget("text") == "Eingangssignal unbekannt · Eingangs-CLIP aktiv"
            assert app.rows[0].level.get() == "0,00 dB"
            assert app.rows[4].flags.get() == "COMP/LIM"
            names = [row.label.get() for row in app.rows if any(widget.winfo_manager() for _, widget in row.widgets)]
            assert names == ["InA", "InB", "InC", "InD", "Out1", "Out2", "Out3", "Out4"]
            assert app.editor_button.winfo_manager() == ""
            assert all(row.apply_button.instate(("disabled",)) for row in app.rows)
            app.mini_button.invoke()
            view = app.mini_settings
            wait(root, lambda: bool(view.tables["mini_channels"].get_children()))
            assert view.tables["mini_channels"].item("7", "values")[1] == "Speaker4"
            assert view.tables["routing_matrix"].item("3", "values")[1:] == ("Aus", "Ein", "Aus", "Ein")
            assert len(view.tables["equalizer"].get_children()) == 28
            assert "301" in " ".join(view.tables["crossover"].item("1", "values"))
            assert "Limit" in view.tables["output_compressors"].item("3", "values")
            assert "31,5 Hz" in view.tables["test_tone"].item("0", "values")
            view.tabs.select(view.pages["presets"])
            wait(root, lambda: len(view.tables["presets"].get_children()) == 31)
            assert "U30" in view.active.get() and "Live Mix" in view.active.get()
            assert "Main Hall" in view.tables["presets"].item("30", "values")
            assert "Default Preset" in view.tables["presets"].item("1", "values")
            app.language_choice.set("English")
            app.change_language()
            assert view.tables["routing_matrix"].item("3", "values")[1:] == ("Off", "On", "Off", "On")
            app.language_choice.set("Deutsch")
            app.change_language()
            assert not usb.dsp.received_write
            usb.dsp.meter_overrides[24] = bytes((0, 1, 2))
            wait(root, lambda: app.mini_status.cget("text") == "Eingangssignal aktiv · Eingangs-CLIP unbekannt")
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert all(any(widget.winfo_manager() for _, widget in row.widgets) for row in app.rows)
            assert app.mini_status.winfo_manager() == ""
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_v0104p_meter_view():
    for transport in ("LAN", "USB"):
        with LoopbackDsp(V0104P) as peer:
            usb = SimulatedUsb(V0104P)
            dsp = usb.dsp if transport == "USB" else peer.dsp
            populate_v0104p_configuration(dsp)
            dsp.config_overrides[1436] = pack("<HH", 3, 17)
            dsp.meter_overrides = {0: bytes.fromhex("35 3f 3a 35 3f 3b 35 3f 3c"), 36: b"\x01"}
            device = UsbDevice("/dev/hidraw99", "Simulated DSP", True)
            with patch("dsp408_controller.ui.list_usb_devices", return_value=[device]), \
                 patch("dsp408_controller.ui.HidLink.open", return_value=nullcontext(usb)):
                root = tk.Tk()
                app = ControllerWindow(root)
                try:
                    app.language_choice.set("Deutsch")
                    app.change_language()
                    app.host.set(peer.server_address[0])
                    app.port.set(str(peer.server_address[1]))
                    app.mode.set(transport)
                    app.change_mode()
                    app.connect_button.invoke()
                    wait(root, lambda: app.firmware.get() == V0104P)
                    assert app.mode_note.cget("text") == "Live-Pegel · Lesemodus"
                    assert [row.flags.get() for row in app.rows[:5]] == ["", "CLIP?", "CLIP", "", "LIM"]
                    assert all(row.apply_button.instate(("disabled",)) and row.mute_button.instate(("disabled",))
                               for row in app.rows)
                    assert all(button.winfo_manager() == "" for button in (
                        app.eq_button, app.routing_button, app.presets_button,
                    ))
                    assert app.editor_button.winfo_manager() == "grid"
                    app.editor_button.invoke()
                    editor = app.editor
                    assert editor.channel.cget("values") == CHANNELS
                    assert editor.channel.instate(("readonly",))
                    assert editor.read_only_label.cget("text") == "Lesemodus"
                    assert editor.filters.winfo_manager() == "grid"
                    assert editor.modes[0].get() == "BW6"
                    assert editor.modes[1].get() == "LR24"
                    editor.channel.current(11)
                    editor.channel.event_generate("<<ComboboxSelected>>")
                    root.update()
                    assert editor.modes[0].get() == "BS30"
                    assert editor.modes[1].get() == "LR24"
                    assert all(entry.instate(("readonly",)) for entry in editor.frequencies)
                    assert all(button.winfo_manager() == "" and button.instate(("disabled",))
                               for button in editor.filter_buttons)
                    assert all(widget.winfo_manager() == "" for widget in (*editor.delay_widgets, *editor.polarity_widgets))
                    editor.hide()

                    for button, dialog, labels, first_threshold in (
                        (app.gates_button, app.gates, CHANNELS[:4], -70),
                        (app.compressors_button, app.compressors, CHANNELS[4:], -30),
                        (app.limiters_button, app.limiters, CHANNELS[4:], -20),
                    ):
                        assert button.winfo_manager() == "grid"
                        button.invoke()
                        wait(root, lambda: len(dialog.rows) == len(labels))
                        assert dialog.rows[0].values.threshold_db == first_threshold
                        assert [dialog.table.item(row, "values")[0] for row in dialog.table.get_children()] == list(labels)
                        assert dialog.note.get() == "Lesemodus"
                        assert dialog.form.winfo_manager() == ""
                        assert dialog.apply_button.instate(("disabled",))
                        dialog.hide()

                    assert app.test_tone_button.winfo_manager() == "grid"
                    app.test_tone_button.invoke()
                    tone = app.test_tone
                    wait(root, lambda: tone.confirmed is not None)
                    assert tone.window.title() == "Testton"
                    assert tone.read_only_label.cget("text") == "Lesemodus"
                    assert tone.read_only_label.winfo_manager() == "grid"
                    assert tone.frequency_label.cget("text") == "Gespeicherte Sinusfrequenz"
                    assert tone.source.get() == "Sinus"
                    assert tone.frequency.get() == "1000 Hz"
                    assert tone.source.instate(("disabled",))
                    assert tone.frequency.instate(("disabled",))
                    assert tone.apply_button.instate(("disabled",))
                    assert not tone.apply_button.winfo_manager()
                    assert not tone.refresh.instate(("disabled",))
                    tone.apply()
                    assert not app.change_pending

                    dsp.config_overrides[1436] = pack("<HH", 1, 2)
                    tone.refresh.invoke()
                    wait(root, lambda: tone.confirmed is not None and tone.confirmed.source_raw == 1)
                    assert tone.source.get() == "Rosa Rauschen"
                    assert tone.frequency.get() == "31,5 Hz"
                    app.language_choice.set("English")
                    app.change_language()
                    assert tone.window.title() == "Test tone"
                    assert tone.read_only_label.cget("text") == "Read-only"
                    assert tone.frequency_label.cget("text") == "Stored sine frequency"
                    assert tone.source.get() == "Pink noise"
                    assert tone.frequency.get() == "31.5 Hz"
                    tone.hide()

                    app.connect_button.invoke()
                    wait(root, lambda: app.worker is None)
                    assert {command for command, _ in dsp.requests} == {0x10, 0x13, 0x27, 0x40}
                finally:
                    root.after_cancel(app.poll_after)
                    root.destroy()


def check_compact_meter_view():
    root = tk.Tk()
    app = ControllerWindow(root)
    try:
        for firmware, output_count in (("DSP204 V0104P", 4), ("DSP206 V0104", 6)):
            with LoopbackDsp(firmware) as peer:
                set_unlinked_crossovers(peer.dsp, output_count)
                peer.dsp.config_overrides[370] = pack("<H", 1)
                peer.dsp.config_overrides[310] = pack("<HHBB", 170, 215, 10, 20)
                peer.dsp.config_overrides[310 + 100 * (output_count - 1)] = pack("<HHBB", 170, 215, 10, 20)
                peer.dsp.meter_overrides = {0: bytes.fromhex("35 3f 3b 35 3f 3a"), 12: bytes.fromhex("b4 3f cf"),
                                            36: b"\x01"}
                app.host.set(peer.server_address[0])
                app.port.set(str(peer.server_address[1]))
                app.connect_button.invoke()
                wait(root, lambda: app.firmware.get() == firmware)
                names = [row.label.get() for row in app.rows
                         if any(widget.winfo_manager() for _, widget in row.widgets)]
                assert names == ["InA", "InB", *(f"Out{i}" for i in range(1, output_count + 1))]
                assert app.rows[0].flags.get() == "CLIP?"
                assert app.rows[4].level.get() == "3.00 dB"
                assert app.rows[4].flags.get() == "CLIP LIM"
                assert app.mode_note.cget("text") == "Live meters · channel controls"
                row = app.rows[4]
                assert row.apply_button.master.winfo_manager()
                assert row.apply_button.instate(("!disabled",))
                row.gain_input.set("-6")
                row.apply_button.invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed" and app.settings[4].gain_db == -6)
                row.mute_button.invoke()
                wait(root, lambda: app.settings[4].muted is True and not app.change_pending)
                app.editor_button.invoke()
                editor = app.editor
                assert editor.window.state() == "normal"
                assert tuple(editor.channel.cget("values")) == tuple(names)
                wait(root, lambda: editor.link_value.cget("text") == "Independent")
                editor.channel.current(2)
                editor.channel.event_generate("<<ComboboxSelected>>")
                assert editor.index == 4
                assert editor.modes[0].get() == "LR24"
                assert editor.frequencies[0].get() == "1000.00"
                assert editor.delay.winfo_manager()
                assert not editor.polarity.winfo_manager()
                assert editor.delay_button.instate(("!disabled",))
                editor.delay_var.set("1.01")
                editor.delay_button.invoke()
                wait(root, lambda: app.settings[4].delay_ms == 1 and not app.change_pending)
                assert [(command, args) for command, args in peer.dsp.requests if command in (0x34, 0x35, 0x38)] == [
                    (0x34, (2, 220, 0)), (0x35, (2, 1)), (0x38, (2, 96, 0)),
                ]
                assert all(button.instate(("!disabled",)) for button in editor.filter_buttons)
                editor.modes[0].current(15)
                editor.filter_buttons[0].invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed")
                assert editor.modes[0].get() == "LR36"
                assert editor.modes[1].get() == "LR48"
                assert [(command, args) for command, args in peer.dsp.requests if command == 0x32] == [
                    (0x32, (2, 170, 0, 15)),
                ]
                assert app.eq_button.winfo_manager()
                assert app.routing_button.winfo_manager()
                peer.dsp.config_overrides[346] = pack("<HHBB", 120, 170, 35, 3)
                peer.dsp.config_overrides[720 if output_count == 4 else 924] = pack("<H", 1)
                app.eq_button.invoke()
                eq = app.equalizer
                wait(root, lambda: eq.index == 0 and len(eq.bands) == 8)
                assert tuple(eq.channel.cget("values")) == tuple(names)
                eq.channel.current(2)
                eq.channel.event_generate("<<ComboboxSelected>>")
                wait(root, lambda: eq.index == 4 and len(eq.bands) == 9)
                assert eq.bands[5].global_bypassed and not eq.bands[5].bypassed
                assert eq.global_bypass.winfo_manager()
                eq.table.selection_set("5")
                eq.select_band()
                eq.variables[2].set("-2")
                eq.bypassed.set(True)
                eq.apply_button.invoke()
                wait(root, lambda: eq.bands[5].bypassed and not app.change_pending)
                assert eq.bands[5].gain_db == -2
                assert [(command, args) for command, args in peer.dsp.requests if command == 0x33] == [
                    (0x33, (2, 5, 100, 0, 170, 0, 35, 3, 1)),
                ]
                for output in range(output_count):
                    peer.dsp.config_overrides[304 + 100 * output] = pack("<3H", 1, 80, 280)
                peer.dsp.config_overrides[404] = pack("<3H", 0x8001, 80, 280)
                app.routing_button.invoke()
                matrix = app.routing
                wait(root, lambda: len(matrix.rows) == output_count)
                assert matrix.rows[1] is None and matrix.invalid_rows.winfo_manager()
                assert matrix.table.item("5", "values")[1:] == ("—", "—")
                assert tuple(matrix.table.cget("displaycolumns")) == ("output", "InA", "InB")
                assert tuple(matrix.input.cget("values")) == ("InA", "InB")
                assert len(matrix.table.get_children()) == output_count
                assert all(not button.winfo_manager() for button in matrix.route_buttons[2:])
                last = output_count + 3
                matrix.table.selection_set(str(last))
                matrix.select_output()
                matrix.input.current(1)
                matrix.select_input()
                matrix.gain.set("-6.29")
                matrix.gain_apply.invoke()
                wait(root, lambda: matrix.rows[-1].gains_raw == (80, 218) and not app.change_pending)
                matrix.route_values[1].set(True)
                matrix.route_apply.invoke()
                wait(root, lambda: matrix.rows[-1].mask == 3 and not app.change_pending)
                assert [(command, args) for command, args in peer.dsp.requests if command in (0x3A, 0x41)] == [
                    (0x41, (output_count + 1, 1, 218, 0)), (0x3A, (output_count + 1, 3)),
                ]
                # Another controller links Out2 and the last physical output after the dialog opens.
                editor.output_table.selection_set(str(last))
                root.update()
                assert editor.index == last
                set_compact_link_groups(peer.dsp, output_count)
                editor.filter_buttons[0].invoke()
                wait(root, lambda: app.status_code[0] == "crossover_linked")
                assert editor.link_value.cget("text") == f"Owner Out2 · Members Out2, Out{output_count}"
                assert editor.filter_buttons[0].instate(("disabled",))
                assert [(command, args) for command, args in peer.dsp.requests if command == 0x32] == [
                    (0x32, (2, 170, 0, 15)),
                ]
                assert app.presets_button.winfo_manager() == ""
                app.connect_button.invoke()
                wait(root, lambda: app.worker is None)
                assert all(widget.winfo_manager() for row in app.rows for _, widget in row.widgets)
                assert all(heading.winfo_manager() for _, heading in app.channel_headings)
                assert {command for command, _ in peer.dsp.requests} == {0x10, 0x13, 0x27, 0x32, 0x33, 0x34, 0x35, 0x38, 0x3A, 0x40, 0x41}
    finally:
        root.after_cancel(app.poll_after)
        root.destroy()


def check_fir_channel_editor():
    with LoopbackDsp("FIR408 V0113P") as peer:
        set_unlinked_fir_crossovers(peer.dsp)
        peer.dsp.config_overrides[1344] = pack("<HHBBBB", 170, 214, 0, 13, 24, 36)
        root = tk.Tk()
        try:
            app = ControllerWindow(root)
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.channel_controls)
            assert app.editor_button.cget("text") == "Kanaleinstellungen …"
            app.editor_button.invoke()
            editor = app.editor
            assert editor.window.state() == "normal"
            assert editor.channel.current() == 0
            assert editor.filters.winfo_manager() == ""
            editor.delay_var.set("0,063")
            editor.delay_button.invoke()
            wait(root, lambda: app.rows[0].delay.get() == "0,063 ms")
            editor.polarity.current(1)
            editor.polarity_button.invoke()
            wait(root, lambda: app.rows[0].polarity.get() == "Invertiert")
            assert peer.dsp.requests.count((0x38, (0, 6, 0))) == 1
            assert peer.dsp.requests.count((0x36, (0, 1))) == 1

            editor.channel.current(11)
            editor.channel.event_generate("<<ComboboxSelected>>")
            root.update()
            wait(root, lambda: not editor.link_read_pending)
            assert editor.filters.winfo_manager() == "grid"
            assert editor.frequencies[0].get() == "1000,00"
            editor.frequencies[1].delete(0, "end")
            editor.frequencies[1].insert(0, "4000,0")
            overview = editor.output_table
            assert len(overview.get_children()) == 8
            assert "1000,00" in " ".join(overview.item("11", "values"))
            editor.delay_var.set("3,5")
            editor.name_var.set("Draft")
            overview.selection_set("4")
            root.update()
            assert editor.index == 4
            overview.selection_set("11")
            root.update()
            assert editor.index == 11
            assert editor.frequencies[1].get() == "4000,0"
            assert editor.delay_var.get() == "3,5" and editor.name_var.get() == "Draft"
            assert "4000,0" not in " ".join(overview.item("11", "values"))
            editor.modes[0].current(10)
            editor.filter_buttons[0].invoke()
            wait(root, lambda: app.crossovers[11][0].mode == 10)
            assert peer.dsp.requests.count((0x32, (11, 170, 0, 10, 24))) == 1
            assert editor.frequencies[1].get() == "4000,0"

            peer.dsp.write_result = "mismatch"
            editor.modes[0].current(20)
            editor.filter_buttons[0].invoke()
            wait(root, lambda: app.status_code[0] == "change_mismatch")
            assert editor.modes[0].get() == "LR24"
            assert editor.frequencies[1].get() == "4000,0"

            peer.dsp.config_overrides[1344] = pack("<HHBBBB", 170, 170, 10, 20, 24, 21)
            editor.filter_buttons[1].invoke()
            wait(root, lambda: app.status_code[0] == "crossover_changed")
            assert "Prüfe die aktuellen Werte" in app.status.get()
            assert editor.frequencies[1].get() == "1000,00"
            assert editor.modes[1].get() == "LR48"
            assert not any(command == 0x31 for command, _ in peer.dsp.requests)
            assert app.worker is not None

            app.language_choice.set("English")
            app.change_language()
            assert editor.window.title() == "Channel settings…"
            assert "Review the current values" in app.status.get()
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert editor.window.state() == "withdrawn"
            assert app.editor_button.winfo_manager() == ""
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_parametric_eq():
    with LoopbackDsp("DSP408 V0104") as peer:
        peer.dsp.config_overrides = {1376: pack("<HHBB", 120, 170, 35, 0)}
        root = tk.Tk()
        callback_errors = []
        root.report_callback_exception = lambda _typ, error, _trace: callback_errors.append(error)
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            assert app.eq_button.cget("text") == "Parametrischer EQ"
            assert [args[0] for cmd, args in peer.dsp.requests if cmd == 0x27] == list(range(29))
            app.eq_button.invoke()
            eq = app.equalizer
            wait(root, lambda: len(eq.bands) == 8)
            eq.channel.current(11)
            eq.channel.event_generate("<<ComboboxSelected>>")
            wait(root, lambda: len(eq.bands) == 9)
            eq.table.selection_set("8")
            wait(root, lambda: eq.selected == 8)
            assert eq.variables[0].get() == "1000,00"
            assert eq.variables[1].get() == "2,97"
            eq.variables[2].set("2,5")
            eq.bypassed.set(True)
            eq.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "change_confirmed")
            assert eq.bands[8].gain_db == 2.5
            assert eq.bands[8].bypassed
            assert eq.variables[1].get() == "2,97"
            assert (0x33, (11, 8, 145, 0, 170, 0, 35, 0, 1)) in peer.dsp.requests
            writes = [args for cmd, args in peer.dsp.requests if cmd == 0x33]
            peer.dsp.config_overrides[1434] = b"\x00\x00"
            eq.variables[2].set("4,5")
            eq.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "peq_stale")
            assert eq.variables[2].get() == "2,5"
            assert not eq.bypassed.get()
            assert [args for cmd, args in peer.dsp.requests if cmd == 0x33] == writes
            root.tk.call("ttk::combobox::Post", str(eq.channel))
            popup = root.tk.call("ttk::combobox::PopdownWindow", str(eq.channel))
            box = f"{popup}.f.l"
            gate = Event()
            peer.reply_gates[(0x40, ())] = gate
            try:
                with patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08):
                    wait(root, lambda: app.meters_delayed)
                    root.tk.call(box, "selection", "clear", 0, "end")
                    root.tk.call(box, "selection", "set", 0)
                    root.tk.call("ttk::combobox::LBSelected", box)
                    root.update()
                    assert eq.channel.current() == eq.index == 11
                    gate.set()
                    wait(root, lambda: not app.meters_delayed)
            finally:
                gate.set()
            eq.table.selection_set("7")
            eq.apply_button.invoke()
            assert not app.change_pending
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert eq.window.state() == "withdrawn"
            assert not callback_errors, callback_errors
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_table_contrast(table):
    style = ttk.Style(table)
    name = table.cget("style") or table.winfo_class()

    def luminance(color):
        channels = [value / 65535 for value in table.winfo_rgb(color)]
        linear = [s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4 for s in channels]
        return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

    for state in ((), ("selected",)):
        colors = [style.lookup(name, option, state) for option in ("background", "foreground")]
        low, high = sorted(luminance(color) for color in colors)
        assert (high + 0.05) / (low + 0.05) >= 4.5, (state, colors)


def check_routing_matrix():
    with LoopbackDsp("DSP408 V0104") as peer:
        peer.dsp.config_overrides = {792: pack("<HHHHH", 1, 280, 275, 260, 218)}
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            assert app.routing_button.cget("text") == "Routing-Matrix"
            assert [args[0] for cmd, args in peer.dsp.requests if cmd == 0x27] == list(range(29))
            app.routing_button.invoke()
            matrix = app.routing
            wait(root, lambda: len(matrix.rows) == 8)
            check_table_contrast(matrix.table)
            assert [args[0] for cmd, args in peer.dsp.requests if cmd == 0x27][29:] == [
                11, 13, 15, 16, 17, 18, 20, 22, 24, 26,
            ]
            assert matrix.table.item("6", "values") == ("Out3", "Ein · 0,0 dB", "Aus · -0,5 dB",
                                                       "Aus · -2,0 dB", "Aus · -6,2 dB")
            matrix.table.selection_set("6")
            wait(root, lambda: matrix.output == 6)
            matrix.route_values[3].set(True)
            matrix.route_apply.invoke()
            wait(root, lambda: matrix.rows[2].mask == 9)
            assert (0x3A, (6, 9)) in peer.dsp.requests
            matrix.input.current(3)
            matrix.input.event_generate("<<ComboboxSelected>>")
            wait(root, lambda: matrix.gain_input == 3)
            assert matrix.gain.get() == "-6,2"
            matrix.gain.set("-20,4")
            matrix.gain_apply.invoke()
            wait(root, lambda: matrix.rows[2].gains_raw[3] == 80)
            assert matrix.gain.get() == "-20,0"
            assert (0x41, (6, 3, 80, 0)) in peer.dsp.requests

            peer.dsp.config_overrides[792] = pack("<HHHHH", 9, 270, 275, 260, 80)
            matrix.route_values[3].set(False)
            matrix.route_apply.invoke()
            wait(root, lambda: app.status_code[0] == "matrix_stale")
            assert matrix.rows[2].gains_db[0] == -1
            assert matrix.route_values[3].get()
            assert [args for cmd, args in peer.dsp.requests if cmd == 0x3A] == [(6, 9)]

            matrix.table.selection_set("7")
            matrix.route_apply.invoke()
            assert not app.change_pending
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert matrix.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_linked_crossover(firmware):
    with LoopbackDsp(firmware) as peer:
        fir = firmware == "FIR408 V0113P"
        (set_fir_link_groups if fir else set_classic_link_groups)(peer.dsp)
        owner, follower = (674, 890) if fir else (678, 886)
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.channel_controls)
            app.editor_button.invoke()
            editor = app.editor
            wait(root, lambda: editor.link_value.cget("text").startswith("Owner InA"))
            if fir:
                assert not editor.lock_reason.winfo_manager()
            else:
                assert editor.filter_buttons[0].instate(("disabled",))
                assert "linked" in editor.lock_reason.cget("text").lower()
            editor.output_table.selection_set("11")
            root.update()
            assert editor.index == 11
            assert "Owner Out2" in editor.link_value.cget("text")
            assert editor.filter_buttons[1].instate(("disabled",))
            editor.output_table.selection_set("4")
            root.update()
            assert editor.filter_buttons[0].instate(("!disabled",))
            # Another controller forms a group after this snapshot.
            peer.dsp.config_overrides[owner] = pack("<H", 5)
            peer.dsp.config_overrides[follower] = pack("<H", 0)
            editor.filter_buttons[0].invoke()
            wait(root, lambda: app.status_code[0] == "crossover_linked")
            assert "Members Out1, Out3" in editor.link_value.cget("text")
            assert editor.filter_buttons[0].instate(("disabled",))
            assert not peer.dsp.received_write
        finally:
            app.stopped.set()
            wait(root, lambda: app.worker is None)
            root.after_cancel(app.poll_after)
            root.destroy()


def check_link_groups(firmware):
    usb = SimulatedUsb(firmware)
    device = UsbDevice("/dev/hidraw99", "Simulated DSP", True)
    with patch("dsp408_controller.ui.list_usb_devices", return_value=[device]), \
         patch("dsp408_controller.ui.HidLink.open", return_value=nullcontext(usb)):
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.mode.set("USB")
            app.change_mode()
            app.connect_button.invoke()
            wait(root, app.channel_editor_available)
            if firmware.startswith(("DSP204", "DSP206")):
                outputs = 4 if firmware.startswith("DSP204") else 6
                set_compact_link_groups(usb.dsp, outputs)
                first = "Owner InA · Members InA, InB"
                last = outputs + 3
                choices = ((4, "Independent"), (1, first), (last, f"Owner Out2 · Members Out2, Out{outputs}"))
                german = f"Hauptkanal Out2 · Mitglieder Out2, Out{outputs}"
                output_link = 494
            else:
                (set_fir_link_groups if firmware in FIR_VERSIONS else set_classic_link_groups)(usb.dsp)
                first = "Owner InA · Members InA, InD"
                choices = ((1, "Independent"), (3, first), (11, "Owner Out2 · Members Out2, Out8"))
                german = "Hauptkanal Out2 · Mitglieder Out2, Out8"
                output_link = 782
            app.editor_button.invoke()
            editor = app.editor
            wait(root, lambda: editor.link_value.cget("text").startswith("Owner"))
            assert editor.link_value.cget("text") == first
            for index, text in choices:
                editor.channel.current(editor.channel_indices.index(index))
                editor.channel.event_generate("<<ComboboxSelected>>")
                root.update()
                assert editor.link_value.cget("text") == text
            app.language_choice.set("Deutsch")
            app.change_language()
            assert editor.link_value.cget("text") == german
            usb.dsp.config_overrides[output_link] = pack("<H", 2)  # Leaves the last output without an owner.
            editor.link_button.invoke()
            wait(root, lambda: not editor.link_read_pending)
            assert editor.link_value.cget("text") == "Unbekannt"
            assert not usb.dsp.received_write
        finally:
            app.stopped.set()
            wait(root, lambda: app.worker is None)
            root.after_cancel(app.poll_after)
            root.destroy()


def check_usb_channel_view():
    for firmware in ("DSP408 V0104", "FIR408 V0113P"):
        check_linked_crossover(firmware)
    for firmware in ("DSP408 V0104", "DSP408 V0104P", "DSP204 V0104", "DSP206 V0104P", *FIR_VERSIONS):
        check_link_groups(firmware)
        collect()
    for firmware, phase, address, index, q in (
        ("DSP408 V0104", 150, 698, 5, b""),
        ("FIR408 V0113P", 148, 1344, 11, b"\x18\x24"),
    ):
        check_usb_profile(firmware, phase, address, index, q)
        collect()


def check_preset_dialog():
    with LoopbackDsp("DSP408 V0104") as peer:
        peer.dsp.preset_flags[19] = 0xFF
        peer.dsp.preset_names[19] = b"Stage"
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_presets)
            app.routing_button.invoke()
            wait(root, lambda: len(app.routing.rows) == 8)
            app.limiters_button.invoke()
            wait(root, lambda: len(app.limiters.rows) == 8)
            app.gates_button.invoke()
            wait(root, lambda: len(app.gates.rows) == 4)
            app.compressors_button.invoke()
            wait(root, lambda: len(app.compressors.rows) == 8)
            app.rows[0].gain_input.set("-43")
            app.editor_button.invoke()
            app.editor.name_var.set("Draft")
            app.presets_button.invoke()
            presets = app.presets
            wait(root, lambda: len(presets.slots) == 21)
            assert presets.active_text.get() == "Aktives Preset · F00"
            presets.table.selection_set("2")
            wait(root, lambda: presets.selected == 2)
            assert presets.load_button.instate(("disabled",))
            assert presets.table.item("2", "values") == ("U02", "—", "Leer")

            presets.table.selection_set("20")
            wait(root, lambda: presets.selected == 20)
            peer.dsp.preset_names[19] = b"New stage"
            presets.load_button.invoke()
            wait(root, lambda: app.status_code[0] == "preset_stale")
            assert presets.selected_text.get() == "U20 · New stage"
            assert not any(command == 0x20 for command, _ in peer.dsp.requests)

            peer.dsp.preset_configurations[20] = {16: b"Lead    ", 148: pack("<H", 250)}
            ack, meter = Event(), Event()
            peer.reply_gates[(0x20, (20,))] = ack
            try:
                presets.load_button.invoke()
                wait(root, lambda: (0x20, (20,)) in peer.dsp.requests)
                assert presets.load_button.instate(("disabled",))
                assert app.rows[0].apply_button.instate(("disabled",))
                peer.reply_gates[(0x40, ())] = meter
                ack.set()
                wait(root, lambda: app.status_code[0] == "preset_verified")
                assert app.preset_text.get() == "Aktives Preset · U20 · New stage"
                assert presets.active_text.get() == app.preset_text.get()
                assert app.rows[0].label.get() == "InA · Lead"
                assert app.rows[0].gain_input.get() == "-3,0"
                assert app.routing.window.state() == "withdrawn"
                assert app.limiters.window.state() == "withdrawn"
                assert app.gates.window.state() == "withdrawn"
                assert app.compressors.window.state() == "withdrawn"
                assert app.editor.window.state() == "withdrawn"
                assert app.rows[0].level.get() == "—"
                assert app.rows[0].apply_button.instate(("disabled",))
                meter.set()
                wait(root, app.can_request_presets)
                assert app.rows[0].level.get() != "—"
                app.editor_button.invoke()
                assert app.editor.name_var.get() == "Lead"
                assert app.editor.name_baseline == b"Lead    "
                assert peer.dsp.requests.count((0x20, (20,))) == 1
            finally:
                ack.set()
                meter.set()
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert presets.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


class SimulatedHidLink(SimulatedUsb, HidLink):
    endpoint = None

    def _send_report(self, data, deadline):
        self.send(data, deadline)


def check_usb_profile(firmware, phase, address, index, q):
    usb = SimulatedHidLink(firmware)
    fir = firmware == FIR_FIRMWARE
    limiter_address, limiter_record = (658, pack("<5H", 15, 49, 499, 2, 167)) if q else (664, pack("<4H", 49, 499, 2, 167))
    usb.dsp.config_overrides = {phase: pack("<HH", 1, 96), address: pack("<HHBB", 170, 300, 10, 20) + q,
                                limiter_address: limiter_record}
    if fir:
        set_unlinked_fir_crossovers(usb.dsp)
        for link, word in ((152, 1), (290, 2), (428, 4), (566, 8)):
            usb.dsp.config_overrides[link] = pack("<H", word)
        usb.dsp.config_overrides[284] = pack("<H", 401)  # Out of range gain on InB.
        usb.dsp.config_overrides[80] = pack("<HHBB", 120, 170, 35, 3)
    device = UsbDevice("/dev/hidraw99", "Simulated DSP", True)
    with patch("dsp408_controller.ui.list_usb_devices", return_value=[device]), \
         patch("dsp408_controller.ui.HidLink.open", return_value=nullcontext(usb)):
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.mode.set("USB")
            app.change_mode()
            app.connect_button.invoke()
            wait(root, app.channel_controls)
            assert app.presets_button.winfo_manager() == ""
            assert app.firmware.get() == firmware
            assert app.mode_box.instate(("disabled",))
            assert app.usb_box.instate(("disabled",))
            editable = [i for i, row in enumerate(app.rows) if row.apply_button.instate(("!disabled",))]
            assert editable == ([0, *range(2, 12)] if fir else [])
            assert all(row.mute_button.instate(("!disabled",)) == fir for row in app.rows)
            if fir:
                out8 = app.rows[11]
                out8.gain_input.set("-4.5")
                out8.apply_button.invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed" and app.settings[11].gain_db == -4.5)
                out8.mute_button.invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed" and app.settings[11].muted is False)
            if firmware == "DSP408 V0104":
                usb.dsp.config_overrides[1436] = pack("<HH", 3, 2)
                assert app.test_tone_button.winfo_manager() == "grid"
                app.test_tone_button.invoke()
                tone = app.test_tone
                wait(root, lambda: tone.confirmed is not None)
                assert tone.frequency.get() == "31.5 Hz"
                assert tone.frequency_label.cget("text") == "Stored sine frequency"
                assert tone.source.instate(("disabled",))
                assert not tone.apply_button.winfo_manager()
                tone.apply()
                assert not app.change_pending
                usb.dsp.config_overrides[1436] = pack("<HH", 1, 17)
                tone.refresh.invoke()
                wait(root, lambda: tone.source.get() == "Pink noise")
                assert tone.frequency.get() == "1000 Hz"
                tone.hide()
                assert not any(command == 0x39 for command, _ in usb.dsp.requests)
            else:
                assert not app.test_tone_button.winfo_manager()
            assert app.rows[0].delay.get() == "1.000 ms"
            assert app.rows[0].polarity.get() == "Inverted"
            app.editor_button.invoke()
            editor = app.editor
            assert editor.channel.instate(("readonly",))
            if fir:
                wait(root, lambda: not editor.link_read_pending)
                assert not editor.read_only_label.winfo_manager()
                assert editor.delay_button.winfo_manager() == "grid"
                assert editor.polarity_button.winfo_manager() == "grid"
                editor.delay_var.set("2")
                editor.delay_button.invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed" and app.settings[0].delay_ms == 2)
                editor.polarity.current(0)
                editor.polarity_button.invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed" and app.settings[0].polarity_inverted is False)
            else:
                assert editor.read_only_label.winfo_manager() == "grid"
            editor.channel.current(index)
            editor.channel.event_generate("<<ComboboxSelected>>")
            root.update()
            assert editor.modes[0].get() == "LR24"
            assert editor.frequencies[0].get() == "1000.00"
            assert editor.frequencies[0].instate(("readonly",)) != fir
            assert editor.modes[1].get() == "LR48"
            assert editor.name_panel.winfo_manager() == ""
            if firmware.startswith("FIR"):
                assert editor.fir_mode_panel.winfo_manager() == "grid"
                assert editor.fir_mode_display.get() == "IIR"
            else:
                assert editor.fir_mode_panel.winfo_manager() == ""
            assert editor.fir_mode_button.winfo_manager() == ""
            if fir:
                for selected, mode in enumerate((15, 14)):
                    assert editor.filter_buttons[selected].instate(("!disabled",))
                    editor.modes[selected].current(mode)
                    editor.filter_buttons[selected].invoke()
                    wait(root, lambda: app.status_code[0] == "change_confirmed")
                    assert app.crossovers[index][selected].mode == mode
                # Another controller links Out8 with Out7 after the confirmed read.
                usb.dsp.config_overrides[1322] = pack("<H", 0xC0)
                usb.dsp.config_overrides[1430] = pack("<H", 0)
                editor.filter_buttons[0].invoke()
                wait(root, lambda: app.status_code[0] == "crossover_linked" and "Owner Out7" in editor.link_value.cget("text"))
                assert editor.channel.instate(("readonly",))
                assert all(button.instate(("disabled",)) for button in editor.filter_buttons)
            else:
                for button in (editor.delay_button, editor.polarity_button, *editor.filter_buttons):
                    assert button.winfo_manager() == ""
                    assert button.instate(("disabled",))
            app.language_choice.set("Deutsch")
            app.change_language()
            assert editor.read_only_label.cget("text") == "Lesemodus"
            editor.hide()
            app.eq_button.invoke()
            eq = app.equalizer
            wait(root, lambda: len(eq.bands) == 8)
            assert eq.channel.instate(("readonly",))
            if fir:
                assert eq.form.winfo_manager() == "grid"
                assert not eq.read_only.winfo_manager()
                usb.dsp.config_overrides[80] = pack("<HHBB", 130, 170, 35, 3)
                eq.variables[2].set("-2")
                eq.apply_button.invoke()
                wait(root, lambda: app.status_code[0] == "peq_stale")
                assert eq.bands[0].gain_db == 1
                eq.variables[2].set("-2")
                eq.apply_button.invoke()
                wait(root, lambda: app.status_code[0] == "change_confirmed")
                assert eq.bands[0].gain_db == -2
            else:
                assert eq.form.winfo_manager() == ""
                assert eq.read_only.cget("text") == "Lesemodus"
                assert eq.apply_button.instate(("disabled",))
            eq.hide()
            app.routing_button.invoke()
            matrix = app.routing
            wait(root, lambda: len(matrix.rows) == 8)
            assert matrix.form.winfo_manager() == ""
            assert matrix.read_only.cget("text") == "Lesemodus"
            assert matrix.route_apply.instate(("disabled",))
            assert matrix.gain_apply.instate(("disabled",))
            matrix.hide()
            app.limiters_button.invoke()
            limiters = app.limiters
            wait(root, lambda: len(limiters.rows) == 8)
            assert limiters.rows[0].values.threshold_db == -6.5
            assert limiters.form.winfo_manager() == ""
            assert limiters.note.get() == "Lesemodus"
            assert limiters.apply_button.instate(("disabled",))
            limiters.hide()
            app.gates_button.invoke()
            gates = app.gates
            wait(root, lambda: len(gates.rows) == 4)
            assert gates.form.winfo_manager() == ""
            assert gates.note.get() == "Lesemodus"
            assert gates.apply_button.instate(("disabled",))
            gates.hide()
            app.compressors_button.invoke()
            compressor = app.compressors
            wait(root, lambda: len(compressor.rows) == (4 if firmware.startswith("FIR") else 8))
            assert compressor.form.winfo_manager() == ""
            assert compressor.note.get() == "Lesemodus"
            assert compressor.apply_button.instate(("disabled",))
            if firmware.startswith("FIR"):
                compressor.hide()
                app.fir_generator_button.invoke()
                generator = app.fir_generator
                wait(root, lambda: len(generator.rows) == 8)
                right_edge = app.fir_generator_button.winfo_rootx() + app.fir_generator_button.winfo_width()
                assert right_edge - root.winfo_rootx() <= min(root.winfo_width(), root.winfo_screenwidth())
                assert generator.form.winfo_manager() == ""
                assert generator.note.get() == "Lesemodus"
            else:
                assert app.fir_generator_button.winfo_manager() == ""
            read_commands = {0x10, 0x13, 0x2C, 0x27, 0x40}
            writes = [cmd for cmd, _ in usb.dsp.requests if cmd not in read_commands]
            assert writes == ([0x34, 0x35, 0x38, 0x36, 0x32, 0x31, 0x33] if fir else [])
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert editor.window.state() == "withdrawn"
        finally:
            app.stopped.set()
            wait(root, lambda: app.worker is None)
            root.after_cancel(app.poll_after)
            root.destroy()


def check_preset_store():
    with LoopbackDsp("FIR408 V0113P") as peer:
        peer.dsp.preset_flags[1] = 0xFF
        peer.dsp.preset_names[1] = b"Existing"
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_presets)
            app.rows[0].gain_input.set("-43,0")
            app.presets_button.invoke()
            presets = app.presets
            wait(root, lambda: len(presets.slots) == 20)
            assert presets.store_form.winfo_manager() == ""
            presets.table.selection_set("1")
            wait(root, lambda: presets.selected == 1)
            assert presets.load_button.instate(("disabled",))
            assert presets.save_button.instate(("disabled",))
            presets.store_name.set("Bühne")
            assert presets.save_button.instate(("disabled",))
            presets.store_name.set("Stage")
            assert presets.save_button.instate(("!disabled",))
            ack = Event()
            peer.reply_gates[(0x21, (1,))] = ack
            try:
                presets.save_button.invoke()
                wait(root, lambda: (0x21, (1,)) in peer.dsp.requests)
                assert presets.save_button.instate(("disabled",))
                assert app.rows[0].apply_button.instate(("disabled",))
                ack.set()
                wait(root, lambda: app.status_code[0] == "preset_stored")
            finally:
                ack.set()
            assert presets.slots[1].occupied and presets.slots[1].name == "Stage"
            assert app.preset_text.get() == "Aktives Preset · U01 · Stage"
            assert app.rows[0].gain_input.get() == "-43,0"
            wait(root, app.can_request_presets)
            assert presets.save_button.instate(("disabled",))

            presets.table.selection_set("2")
            wait(root, lambda: presets.selected == 2)
            presets.store_name.set("New")
            assert presets.save_button.instate(("disabled",))
            assert "U02" in presets.overwrite_button.cget("text")
            presets.overwrite_button.invoke()
            assert presets.save_button.instate(("!disabled",))
            peer.dsp.preset_names[1] = b"Changed"
            presets.save_button.invoke()
            wait(root, lambda: app.status_code[0] == "store_stale")
            assert not presets.overwrite.get()
            assert presets.save_button.instate(("disabled",))
            assert presets.slots[2].name == "Changed"
            assert [args for command, args in peer.dsp.requests if command == 0x21] == [(1,)]
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_compact_dynamics():
    with LoopbackDsp("DSP206 V0104P") as peer:
        compact_dynamics_fixture(peer, 6)
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.mode.set("LAN")
            app.host.set("127.0.0.1")
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, lambda: bool(app.meters) and app.gates_button.winfo_manager())
            assert not app.meters[-1].panel_limit

            app.gates_button.invoke()
            gate = app.gates
            wait(root, lambda: len(gate.rows) == 2)
            assert gate.table.get_children() == ("0", "1")
            gate.table.selection_set("1")
            wait(root, lambda: gate.input == 1)
            gate.fields[0].set("-51.5")
            gate.apply_button.invoke()
            wait(root, lambda: gate.rows[1].threshold_raw == 77 and not app.change_pending)
            gate.hide()

            app.compressors_button.invoke()
            comp = app.compressors
            wait(root, lambda: len(comp.rows) == 6)
            assert comp.table.get_children() == tuple(str(index) for index in range(4, 10))
            comp.table.selection_set("9")
            wait(root, lambda: comp.selected == 9)
            assert not comp.type_field.winfo_manager()
            comp.ratio.current(3)
            comp.apply_button.invoke()
            wait(root, lambda: comp.rows[-1].ratio == 3 and app.meters[-1].panel_limit)
            comp.hide()

            app.limiters_button.invoke()
            limiter = app.limiters
            wait(root, lambda: len(limiter.rows) == 6)
            assert limiter.table.get_children() == tuple(str(index) for index in range(4, 10))
            limiter.table.selection_set("9")
            wait(root, lambda: limiter.output == 9)
            peer.dsp.config_overrides[394] = dynamics_words(0x21)
            peer.dsp.config_overrides[894] = dynamics_words(0)
            limiter.fields[0].set("-3.5")
            limiter.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "dynamics_linked")
            assert app.worker is not None
            assert [command for command, _ in peer.dsp.requests if command in (0x30, 0x3E, 0x3F)] == [0x3E, 0x30]
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_lan_test_tone():
    for firmware, block, address in (("DSP204 V0104P", 14, 712), ("DSP408 V0104", 28, 1436)):
        check_lan_test_tone_profile(firmware, block, address)
        collect()


def check_lan_test_tone_profile(firmware, block, address):
    with LoopbackDsp(firmware) as peer:
        faults = tone_fixture(peer, block, address, (0x103, 2))
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            assert not app.test_tone_button.winfo_manager()
            app.host.set("127.0.0.1")
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, lambda: app.test_tone_button.winfo_manager())
            app.test_tone_button.invoke()
            tone = app.test_tone
            wait(root, lambda: tone.confirmed is not None)
            assert tone.frequency_label.cget("text") == "Sine frequency"
            assert "0x0103" in tone.source.get()
            assert tone.frequency.get() == "31.5 Hz"
            app.language_choice.set("Deutsch")
            app.change_language()
            assert tone.window.title() == "Testton"
            assert tone.frequency.get() == "31,5 Hz"

            peer.dsp.config_overrides[address] = pack("<HH", 0, 28)
            tone.source.current(1)
            tone.source.event_generate("<<ComboboxSelected>>")
            tone.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "test_tone_verified")
            assert tone.source.get() == "Rosa Rauschen"
            assert tone.frequency.current() == 28
            assert (0x39, (1, 28)) in peer.dsp.requests

            peer.dsp.config_overrides[address] = pack("<HH", 1, 0x100)
            tone.source.current(2)
            tone.source.event_generate("<<ComboboxSelected>>")
            tone.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "test_tone_selector_unknown")
            assert "0x0100" in tone.frequency.get()
            assert app.worker is not None
            assert (0x39, (2, 0)) not in peer.dsp.requests

            tone.source.current(3)
            tone.source.event_generate("<<ComboboxSelected>>")
            assert tone.frequency.instate(("readonly",))
            tone.frequency.current(17)
            tone.frequency.event_generate("<<ComboboxSelected>>")
            ack = Event()
            peer.reply_gates[(0x39, (3, 17))] = ack
            try:
                tone.apply_button.invoke()
                assert tone.confirmed is None
                assert tone.apply_button.instate(("disabled",))
                wait(root, lambda: (0x39, (3, 17)) in peer.dsp.requests)
            finally:
                ack.set()
            wait(root, lambda: app.status_code[0] == "test_tone_verified")
            assert tone.confirmed.sine_selector == 17

            faults.add("wrong-selector")
            tone.source.current(0)
            tone.source.event_generate("<<ComboboxSelected>>")
            tone.apply_button.invoke()
            wait(root, lambda: app.worker is None)
            assert app.status_code[0] == "test_tone_unverified"
            assert tone.confirmed is None
            assert tone.window.state() == "withdrawn"
            assert not app.test_tone_button.winfo_manager()
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def main():
    for check in (check_language_switch_with_empty_choices, check_action_icons, check_lan_connection,
                  check_mini_preset_simulation, check_mini_meter_view, check_v0104p_meter_view, check_compact_meter_view,
                  check_fir_channel_editor, check_parametric_eq,
                  check_routing_matrix, check_preset_dialog, check_preset_store, check_gates,
                  check_limiters, check_compressors, check_compact_dynamics, check_channel_names, check_fir_mode, check_fir_generator,
                  check_fir_export, check_lan_test_tone,
                  check_usb_channel_view):
        check()
        # Collect the destroyed Tk root before the next network worker starts.
        collect()
    print("Tkinter LAN and USB edits, test tone, FIR generator/export, dynamics, presets, and meter views passed.")


def check_fir_export():
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from tests.test_fir_export import RAW_VALUES, window_data

    with TemporaryDirectory() as folder, LoopbackDsp("FIR408 V0113P") as peer:
        root = tk.Tk()
        app = ControllerWindow(root)
        destination = Path(folder, "Out8.txt")
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            app.fir_export_button.invoke()
            export = app.fir_export
            assert export.window.title() == "FIR-Koeffizienten exportieren"
            export.channel.current(2)
            peer.dsp.fir_window_data = window_data(11)
            with patch("dsp408_controller.fir_export_ui.filedialog.asksaveasfilename", return_value="") as chooser:
                export.export_button.invoke()
                wait(root, lambda: app.status_code[0] == "fir_export_cancelled")
                chooser.assert_called_once()
                assert list(Path(folder).iterdir()) == []
            with patch("dsp408_controller.fir_export_ui.filedialog.asksaveasfilename",
                       return_value=str(destination)) as chooser:
                export.export_button.invoke()
                wait(root, lambda: app.status_code[0] == "fir_export_saved")
                assert chooser.call_args.kwargs["initialfile"] == "DSP408-Out8-FIR-512.txt"
                coeffs = map(float, destination.read_text(encoding="utf-8").splitlines())
                assert pack("<512f", *coeffs) == RAW_VALUES
            peer.dsp.fir_window_data[1181] = bytes([255]) * 52
            with patch("dsp408_controller.fir_export_ui.filedialog.asksaveasfilename") as chooser:
                export.export_button.invoke()
                wait(root, lambda: app.status_code[0] == "fir_coefficients_unavailable")
                chooser.assert_not_called()
            assert app.can_request_settings()
            assert not peer.dsp.received_write
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert export.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_fir_generator():
    with LoopbackDsp("FIR408 V0113P") as peer:
        peer.dsp.config_overrides.update({
            596: pack("<BBHHH", 3, 10, 0, 300, 8),
            812: pack("<BBHHH", 4, 255, 65535, 65535, 512),
        })
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            app.fir_generator_button.invoke()
            generator = app.fir_generator
            wait(root, lambda: len(generator.rows) == 8)
            assert generator.window.title() == "FIR-Generator"
            assert generator.fields[0].get() == "19,69"
            generator.table.selection_set("6")
            wait(root, lambda: generator.selected == 6)
            assert generator.form.winfo_manager() == ""
            assert generator.table.item("6", "values") == ("Out3", "Extern", "—", "—", "—", "512")
            generator.table.selection_set("4")
            wait(root, lambda: generator.selected == 4)
            generator.kind.current(0)
            generator.fields[2].set("544")
            generator.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "change_confirmed")
            expected = pack("<BBHHH", 0, 10, 0, 300, 9)
            assert (0x4B, (4, *expected)) in peer.dsp.requests
            peer.dsp.config_overrides[596] = expected[:-2] + pack("<H", 10)
            generator.fields[2].set("608")
            generator.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "fir_generator_stale")
            assert generator.fields[2].get() == "576"
            assert sum(code == 0x4B for code, _ in peer.dsp.requests) == 1
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert generator.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_fir_mode():
    with LoopbackDsp("FIR408 V0113P") as peer:
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            app.editor_button.invoke()
            editor = app.editor
            assert editor.fir_mode_panel.winfo_manager() == ""
            editor.channel.current(11)
            editor.channel.event_generate("<<ComboboxSelected>>")
            wait(root, lambda: editor.fir_mode_display.get() == "IIR")
            assert editor.fir_mode_panel.winfo_manager() == "grid"
            editor.fir_mode_select.current(1)
            editor.fir_mode_select.event_generate("<<ComboboxSelected>>")
            app.language_choice.set("Deutsch")
            app.change_language()
            assert editor.fir_mode_select.get() == "FIR"
            editor.channel.current(10)
            editor.apply_fir_mode()
            assert not peer.dsp.received_write
            editor.channel.current(11)
            editor.fir_mode_button.invoke()
            wait(root, lambda: app.status_code[0] == "fir_mode_verified")
            assert editor.fir_mode_display.get() == "FIR"
            assert (0x4C, (11, 1)) in peer.dsp.requests

            peer.dsp.config_overrides[1342] = bytes((2,))
            editor.fir_mode_select.current(0)
            editor.fir_mode_select.event_generate("<<ComboboxSelected>>")
            root.update()
            editor.fir_mode_button.invoke()
            wait(root, lambda: app.status_code[0] == "fir_mode_stale")
            assert editor.fir_mode_display.get() == "Nicht verfügbar"
            assert editor.fir_mode_select.winfo_manager() == ""
            assert sum(code == 0x4C for code, _ in peer.dsp.requests) == 1
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert editor.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_channel_names():
    with LoopbackDsp("DSP408 V0104") as peer:
        peer.dsp.config_overrides[296] = b"Center  "
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            app.editor_button.invoke()
            editor = app.editor
            editor.channel.current(2)
            editor.channel.event_generate("<<ComboboxSelected>>")
            wait(root, lambda: editor.name_var.get() == "Center")
            assert editor.name_button.instate(("disabled",))
            editor.name_var.set("Bühne")
            editor.name_button.invoke()
            assert app.status_code[0] == "invalid_channel_name"
            assert not peer.dsp.received_write
            editor.name_var.set("Front L")
            app.language_choice.set("Deutsch")
            app.change_language()
            assert editor.name_var.get() == "Front L"
            editor.channel.current(3)
            editor.apply_name()
            assert not peer.dsp.received_write
            editor.channel.current(2)

            peer.dsp.config_overrides[296] = b"Center\0\0"
            editor.name_button.invoke()
            wait(root, lambda: app.status_code[0] == "name_stale")
            assert editor.name_var.get() == "Center"
            assert not peer.dsp.received_write
            editor.delay_var.set("42,125")
            editor.name_var.set("Front L")
            editor.name_button.invoke()
            wait(root, lambda: app.status_code[0] == "name_verified")
            assert app.rows[2].label.get() == "InC · Front L"
            assert editor.channel.get() == "InC · Front L"
            assert editor.delay_var.get() == "42,125"
            assert (0x3D, (2, *b"Front L\0")) in peer.dsp.requests
            editor.name_var.set("")
            editor.name_button.invoke()
            wait(root, lambda: app.rows[2].label.get() == "InC")
            assert editor.channel.get() == "InC"
            assert editor.name_button.instate(("disabled",))
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert editor.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_compressors():
    with LoopbackDsp("FIR408 V0113P") as peer:
        peer.dsp.config_overrides[542] = pack("<6HBB", 15, 9, 99, 4, 180, 0, 0xA5, 0)
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            app.compressors_button.invoke()
            compressor = app.compressors
            wait(root, lambda: len(compressor.rows) == 4)
            assert compressor.window.title() == "Eingangskompressoren"
            assert compressor.selected == 3
            assert compressor.frequency.get() == "19,69"
            assert compressor.type_field.current() == 0
            compressor.threshold.set("-6,26")
            compressor.type_field.current(9)
            compressor.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "change_confirmed")
            assert compressor.threshold.get() == "-6,5"
            expected = pack("<6HBB", 15, 9, 99, 4, 167, 0, 0xA5, 9)
            assert (0x30, (3, *expected)) in peer.dsp.requests
            peer.dsp.config_overrides[542] = expected[:12] + bytes((0xDE, 9))
            compressor.threshold.set("-30")
            compressor.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "compressor_stale")
            assert compressor.threshold.get() == "-6,5"
            assert sum(cmd == 0x30 for cmd, _ in peer.dsp.requests) == 1
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert compressor.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_gates():
    with LoopbackDsp("DSP408 V0104") as peer:
        peer.dsp.config_overrides[444] = pack("<4H", 9, 0, 1, 180)
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            app.gates_button.invoke()
            gates = app.gates
            wait(root, lambda: len(gates.rows) == 4)
            assert gates.window.title() == "Eingangsgates"
            assert gates.table.heading("hold", "text") == "Haltezeit (ms)"
            gates.table.selection_set("3")
            wait(root, lambda: gates.input == 3)
            assert [field.get() for field in gates.fields] == ["0,0", "10", "1", "2"]
            gates.apply_button.invoke()
            assert app.status_code[0] == "invalid_gate"
            assert not peer.dsp.received_write
            for field, value in zip(gates.fields, ("-65,25", "999", "3000", "999")):
                field.set(value)
            gates.table.selection_set("2")
            gates.apply()
            assert not peer.dsp.received_write
            gates.table.selection_set("3")
            gates.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "change_confirmed")
            assert gates.fields[0].get() == "-65,0"
            assert (0x3E, (3, *pack("<4H", 998, 2999, 998, 50))) in peer.dsp.requests
            peer.dsp.config_overrides[444] = pack("<4H", 265, 2999, 998, 50)
            gates.fields[0].set("-50")
            gates.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "gate_stale")
            assert gates.fields[1].get() == "266"
            assert sum(cmd == 0x3E for cmd, _ in peer.dsp.requests) == 1
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert gates.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


def check_limiters():
    with LoopbackDsp("FIR408 V0113P") as peer:
        peer.dsp.config_overrides[1198] = pack("<5H", 15, 49, 499, 0, 220)
        root = tk.Tk()
        app = ControllerWindow(root)
        try:
            app.language_choice.set("Deutsch")
            app.change_language()
            app.host.set(peer.server_address[0])
            app.port.set(str(peer.server_address[1]))
            app.connect_button.invoke()
            wait(root, app.can_request_settings)
            assert [args[0] for cmd, args in peer.dsp.requests if cmd == 0x27] == list(range(32))
            app.limiters_button.invoke()
            limits = app.limiters
            wait(root, lambda: len(limits.rows) == 8)
            assert limits.output == 9
            assert limits.table.heading("limiter_threshold", "text") == "Schwelle (dB)"
            assert limits.ratio.current() == 15
            limits.fields[0].set("-6,26")
            limits.fields[1].set("10")
            limits.fields[2].set("100")
            limits.fields[3].set("2")
            limits.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "change_confirmed")
            assert limits.fields[0].get() == "-6,5"
            assert (0x3F, (9, *pack("<5H", 15, 9, 99, 2, 167))) in peer.dsp.requests
            peer.dsp.config_overrides[1198] = pack("<5H", 0x010F, 9, 99, 0x0102, 167)
            limits.fields[0].set("-7,5")
            limits.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == "limiter_stale")
            assert limits.table.item("9", "values") == ("Out6", "-6,5 dB", "271", "10", "100", "258")
            assert limits.form.winfo_manager() == ""
            assert limits.apply_button.instate(("disabled",))
            assert sum(cmd == 0x3F for cmd, _ in peer.dsp.requests) == 1
            app.connect_button.invoke()
            wait(root, lambda: app.worker is None)
            assert limits.window.state() == "withdrawn"
        finally:
            root.after_cancel(app.poll_after)
            root.destroy()


if __name__ == "__main__":
    main()
