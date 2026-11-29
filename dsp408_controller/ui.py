"""Tkinter desktop view with a worker for DSP I/O."""

import tkinter as tk
from math import ceil, floor
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Event, Thread
from tkinter import font, ttk
from typing import Literal

from .compressor_ui import CompressorEdit, CompressorEditor
from .equalizer import supports_compact_peq
from .equalizer_ui import EqualizerEditor, PeqEdit
from .fir_export_ui import FirExportDialog
from .fir_generator_ui import FirGeneratorEdit, FirGeneratorEditor
from .gate_ui import GateEdit, GateEditor
from .limiter_ui import LimiterEdit, LimiterEditor
from .link_group_ui import LinkGroupEditor
from .link_groups import LinkEditPlan, LinkEditRequest, LinkEditStore
from .links import HidLink, TcpLink, UsbDevice, list_usb_devices
from .mini_ui import MiniPresetSimulationView, MiniSettingsView
from .preset_ui import PresetEditor, StoreEdit
from .presets import PresetSlot
from .protocol import (
    CHANNEL_LINK_FIRMWARES, CHANNELS, CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE, COMPACT_METER_LAYOUTS,
    CROSSOVER_MODES, DELAY_STEPS_PER_MS, FIR_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE, FIR_MODES,
    FIRST_OUTPUT, MINI_FIRMWARE,
    ActivePreset, CrossoverEdit, CrossoverPair, DspError, FirMode, LinkGroup, Meter, Settings,
    crossover_frequency_word, crossover_link_addresses, crossover_location, decode_label, delay_word, encode_channel_name, gain_word,
    is_meter_only_firmware, meter_channel_indices, supports_compact_crossover, supports_compact_scalars, uses_classic_meters,
)
from .routing import supports_compact_matrix
from .routing_ui import MatrixEdit, RoutingEditor
from .session import DspSession
from .tone import supports_test_tone_read, supports_test_tone_write
from .tone_ui import TestToneEdit, TestToneEditor
from .widgets import ButtonIcons, Combobox, SymbolButton

APP_NAME = "DSP408 Console"

TEXT = {
    "language": ("Language", "Sprache"),
    "connection": ("Connection", "Verbindung"),
    "active_preset": ("Active preset", "Aktives Preset"),
    "presets": ("Presets", "Presets"),
    "preset_slot": ("Slot", "Speicherplatz"),
    "preset_name": ("Name", "Name"),
    "preset_empty": ("Empty", "Leer"),
    "preset_active": ("Active", "Aktiv"),
    "load_preset": ("Load preset", "Preset laden"),
    "store_preset": ("Save active settings", "Aktive Einstellungen speichern"),
    "store_preset_name": ("Preset name (1–14 ASCII characters)", "Preset-Name (1–14 ASCII-Zeichen)"),
    "confirm_preset_overwrite": ("Overwrite the stored preset in {slot}", "Gespeichertes Preset in {slot} überschreiben"),
    "preset_replaces_settings": ("Loading replaces the active DSP settings.",
                                 "Beim Laden werden die aktiven DSP-Einstellungen ersetzt."),
    "address": ("DSP address", "DSP-Adresse"),
    "port": ("Port", "Port"),
    "device": ("USB device", "USB-Gerät"),
    "refresh": ("Refresh", "Aktualisieren"),
    "connect": ("Connect", "Verbinden"),
    "disconnect": ("Disconnect", "Trennen"),
    "channel": ("Channel", "Kanal"),
    "gain": ("Gain", "Gain"),
    "edit_gain": ("Set gain (dB)", "Gain setzen (dB)"),
    "apply": ("Apply", "Setzen"),
    "mute": ("Mute", "Stumm"),
    "level": ("Live level", "Live-Pegel"),
    "delay": ("Delay", "Delay"),
    "polarity": ("Polarity", "Polarität"),
    "polarity_normal": ("Normal", "Normal"),
    "polarity_inverted": ("Inverted", "Invertiert"),
    "channel_settings": ("Channel settings…", "Kanaleinstellungen …"),
    "link_group": ("Link group", "Kanalverknüpfung"),
    "link_group_read": ("Read links", "Verknüpfungen lesen"),
    "link_group_reading": ("Reading link groups …", "Kanalverknüpfungen werden gelesen …"),
    "link_group_loaded": ("Link groups read.", "Kanalverknüpfungen gelesen."),
    "link_group_unknown": ("Unknown", "Unbekannt"),
    "link_group_independent": ("Independent", "Unverknüpft"),
    "link_group_members": ("Owner {owner} · Members {members}", "Hauptkanal {owner} · Mitglieder {members}"),
    "channel_links": ("Channel links", "Kanalverknüpfungen"),
    "link_edit_create": ("Preview group", "Gruppenvorschau"),
    "link_edit_dissolve": ("Preview dissolution", "Auflösung prüfen"),
    "link_edit_apply": ("Apply link change", "Verknüpfung anwenden"),
    "link_edit_resume": ("Resume saved link change", "Gespeicherte Änderung fortsetzen"),
    "link_edit_forget": ("Discard saved plan", "Gespeicherten Plan verwerfen"),
    "link_edit_forget_question": (
        "Discard the saved plan? Any rows already written to the DSP remain as they are.",
        "Gespeicherten Plan verwerfen? Bereits an den DSP gesendete Zeilen bleiben erhalten."),
    "link_edit_instructions": (
        "Select two or more independent channels in one bank to preview a group. Select one linked channel to dissolve its group.",
        "Wähle mindestens zwei unverknüpfte Kanäle einer Bank für eine Gruppenvorschau. Wähle zum Auflösen ein Gruppenmitglied."),
    "link_edit_copy": ("{owner} leads the group. The DSP will copy its processing settings to {members}.",
                       "{owner} führt die Gruppe. Der DSP kopiert dessen Verarbeitungseinstellungen auf {members}."),
    "link_edit_copy_fir": (
        "{owner} leads the group. The DSP will copy its processing settings and stored FIR coefficients to {members}.",
        "{owner} führt die Gruppe. Der DSP kopiert dessen Verarbeitungseinstellungen und gespeicherte FIR-Koeffizienten auf {members}."),
    "link_edit_copy_mini_input": (
        "{owner} leads the group. The DSP will copy its gain, mute, polarity and gate settings to {members}.",
        "{owner} führt die Gruppe. Der DSP kopiert Gain, Stummschaltung, Polarität und Gate auf {members}."),
    "link_edit_copy_mini_output": (
        "{owner} leads the group. The DSP will copy its gain, mute, polarity, delay, crossover, PEQ and compressor settings to {members}.",
        "{owner} führt die Gruppe. Der DSP kopiert Gain, Stummschaltung, Polarität, Delay, Frequenzweichen, PEQ und Kompressor auf {members}."),
    "link_edit_keep": ("{members} will become independent and keep their current processing settings.",
                       "{members} werden unverknüpft und behalten ihre aktuellen Verarbeitungseinstellungen."),
    "link_edit_preset": ("Active preset {slot} · {firmware}", "Aktives Preset {slot} · {firmware}"),
    "link_edit_taps": ("Projected active FIR taps across both banks ({taps} / {limit})",
                       "Geplante aktive FIR-Taps beider Bänke ({taps} / {limit})"),
    "link_edit_saved": ("Resume the saved plan to check the DSP and finish the change.",
                        "Setze den gespeicherten Plan fort, um den DSP zu prüfen und die Änderung abzuschließen."),
    "link_edit_planning": ("Reading the active preset and configuration …", "Aktives Preset und Konfiguration werden gelesen …"),
    "link_edit_prepared": ("Review the planned change before applying.", "Prüfe die geplante Änderung vor dem Anwenden."),
    "link_edit_applying": ("Applying and verifying link groups …", "Kanalverknüpfungen werden angewendet und geprüft …"),
    "link_edit_applied": ("Channel link change verified.", "Änderung der Kanalverknüpfung bestätigt."),
    "link_edit_selection": ("Choose independent channels in one bank or one member of an existing group.",
                            "Wähle unverknüpfte Kanäle einer Bank oder ein Mitglied einer bestehenden Gruppe."),
    "link_edit_groups_invalid": ("Both banks need valid link groups before you can edit them.",
                                 "Vor dem Bearbeiten müssen beide Bänke gültige Verknüpfungen haben."),
    "link_edit_stale": ("The active preset or configuration differs from the saved plan.",
                        "Das aktive Preset oder die Konfiguration weicht vom gespeicherten Plan ab."),
    "link_edit_device": ("The saved plan belongs to a different DSP endpoint or firmware.",
                         "Der gespeicherte Plan gehört zu einem anderen DSP-Endpunkt oder einer anderen Firmware."),
    "link_edit_budget": ("The proposed groups exceed the limit of 4096 active FIR taps.",
                         "Die geplanten Gruppen überschreiten die Grenze von 4096 aktiven FIR-Taps."),
    "link_edit_interrupted": ("Reconnect to the DSP and explicitly resume the saved link change.",
                              "Verbinde den DSP erneut und setze die gespeicherte Änderung ausdrücklich fort."),
    "link_edit_storage": ("The locally saved link plan could not be read or updated.",
                          "Der lokal gespeicherte Verknüpfungsplan konnte nicht gelesen oder aktualisiert werden."),
    "link_edit_saved_note": ("Saved channel link change", "Gespeicherte Kanalverknüpfung"),
    "output_crossovers": ("Output crossovers", "Ausgangsweichen"),
    "lock_linked": ("Crossover locked for linked channels.", "Frequenzweiche für verknüpfte Kanäle gesperrt."),
    "lock_unknown": ("Crossover locked until independent ownership is confirmed.",
                     "Frequenzweiche gesperrt, bis der Kanal als unverknüpft bestätigt ist."),
    "channel_name": ("Channel name", "Kanalname"),
    "channel_name_hint": ("Up to 8 ASCII characters. Leave blank to clear.",
                          "Bis zu 8 ASCII-Zeichen. Zum Löschen leer lassen."),
    "invalid_channel_name": ("Enter up to 8 printable ASCII characters.",
                             "Gib bis zu 8 druckbare ASCII-Zeichen ein."),
    "name_verified": ("Channel name confirmed.", "Kanalname bestätigt."),
    "name_stale": ("The channel name changed on the DSP. Review the current name before editing.",
                   "Der Kanalname wurde am DSP geändert. Prüfe den aktuellen Namen vor dem Bearbeiten."),
    "name_mismatch": ("The readback differs. The DSP's current name is shown.",
                      "Die Rückmeldung weicht ab. Der aktuelle Name vom DSP wird angezeigt."),
    "fir_mode": ("Signal path", "Signalpfad"),
    "fir_mode_unknown": ("Unavailable", "Nicht verfügbar"),
    "fir_mode_unavailable": ("FIR/IIR is available on FIR408 V0113P outputs.",
                             "Die FIR/IIR-Umschaltung ist an den Ausgängen des FIR408 V0113P verfügbar."),
    "invalid_fir_mode": ("Choose IIR or FIR.", "Wähle IIR oder FIR."),
    "fir_mode_verified": ("Signal path confirmed.", "Signalpfad bestätigt."),
    "fir_mode_stale": ("The signal path changed on the DSP. Review the current mode before editing.",
                       "Der Signalpfad wurde am DSP geändert. Prüfe den aktuellen Modus vor dem Bearbeiten."),
    "fir_mode_mismatch": ("The readback differs. The DSP's current mode is shown.",
                          "Die Rückmeldung weicht ab. Der aktuelle Modus vom DSP wird angezeigt."),
    "fir_generator": ("FIR generator", "FIR-Generator"),
    "fir_export": ("Export FIR coefficients", "FIR-Koeffizienten exportieren"),
    "fir_export_description": ("Read the first 512 coefficients from the selected channel and save them as text.",
                               "Lies die ersten 512 Koeffizienten des gewählten Kanals aus und speichere sie als Text."),
    "fir_export_action": ("Export", "Exportieren"),
    "fir_export_reading": ("Reading FIR coefficients …", "FIR-Koeffizienten werden gelesen …"),
    "fir_export_choose_file": ("Choose where to save the 512 coefficients.", "Wähle den Speicherort für die 512 Koeffizienten."),
    "fir_export_save_title": ("Save FIR coefficients", "FIR-Koeffizienten speichern"),
    "fir_export_text_file": ("Text file", "Textdatei"),
    "fir_export_saved": ("512 FIR coefficients saved.", "512 FIR-Koeffizienten gespeichert."),
    "fir_export_cancelled": ("FIR export canceled.", "FIR-Export abgebrochen."),
    "fir_export_save_failed": ("Could not save the FIR file.", "Die FIR-Datei konnte nicht gespeichert werden."),
    "fir_export_requires_lan": ("FIR export requires an Ethernet connection.", "Der FIR-Export benötigt eine LAN-Verbindung."),
    "fir_export_unsupported": ("FIR export supports InA, InB, and Out8 on FIR408 V0113P.",
                               "Der FIR-Export ist für InA, InB und Out8 am FIR408 V0113P verfügbar."),
    "fir_coefficients_unavailable": ("The DSP reported no readable coefficients for this channel.",
                                    "Der DSP meldet keine lesbaren Koeffizienten für diesen Kanal."),
    "fir_coefficients_incomplete": ("FIR coefficients are incomplete or invalid.",
                                   "Die FIR-Koeffizienten sind unvollständig oder ungültig."),
    "fir_coefficients_read_failed": ("Could not read the FIR coefficients. Reconnect before trying again.",
                                    "Die FIR-Koeffizienten konnten nicht gelesen werden. Stelle die Verbindung erneut her."),
    "fir_window": ("Window", "Fenster"),
    "fir_window_rectangular": ("Rectangular", "Rechteck"),
    "fir_window_sine": ("Sine", "Sinus"),
    "fir_hp": ("HP (Hz)", "HP (Hz)"),
    "fir_lp": ("LP (Hz)", "LP (Hz)"),
    "fir_taps": ("Taps", "Taps"),
    "fir_type_bypass": ("Bypass", "Bypass"),
    "fir_type_lowpass": ("Low-pass", "Tiefpass"),
    "fir_type_highpass": ("High-pass", "Hochpass"),
    "fir_type_bandpass": ("Band-pass", "Bandpass"),
    "fir_type_external": ("External", "Extern"),
    "fir_generator_unavailable": ("The FIR generator requires FIR408 V0113P.",
                                  "Der FIR-Generator benötigt FIR408 V0113P."),
    "fir_generator_external": ("An external filter is stored on this output.",
                               "An diesem Ausgang ist ein externer Filter gespeichert."),
    "fir_generator_read_only": ("Generator edits are available on Out1, Out2 and Out8.",
                                "Der Generator lässt sich an Out1, Out2 und Out8 bearbeiten."),
    "fir_generator_unknown": ("Some stored generator settings are unavailable.",
                               "Einige gespeicherte Generatorwerte sind nicht verfügbar."),
    "invalid_fir_generator": ("Choose a filter type and window, 19.686266–20160 Hz for both frequencies, "
                              "and 256–1024 taps in steps of 32.",
                              "Wähle Filtertyp und Fenster, für beide Frequenzen 19,686266–20160 Hz "
                              "und 256–1024 Taps in 32er-Schritten."),
    "equalizer": ("Parametric EQ", "Parametrischer EQ"),
    "routing_matrix": ("Routing matrix", "Routing-Matrix"),
    "test_tone": ("Test tone", "Testton"),
    "test_tone_source": ("Source", "Quelle"),
    "test_tone_frequency": ("Sine frequency", "Sinusfrequenz"),
    "test_tone_stored_frequency": ("Stored sine frequency", "Gespeicherte Sinusfrequenz"),
    "test_tone_analog": ("Analog input", "Analogeingang"),
    "test_tone_pink": ("Pink noise", "Rosa Rauschen"),
    "test_tone_white": ("White noise", "Weißes Rauschen"),
    "test_tone_sine": ("Sine", "Sinus"),
    "test_tone_unknown": ("Unknown", "Unbekannt"),
    "test_tone_reading": ("Reading test tone …", "Testton wird ausgelesen …"),
    "test_tone_loaded": ("Test tone settings loaded.", "Testtoneinstellungen geladen."),
    "test_tone_applying": ("Applying test tone …", "Testton wird gesetzt …"),
    "test_tone_verified": ("Test tone confirmed.", "Testton bestätigt."),
    "invalid_test_tone": ("Choose a valid source and sine frequency.", "Wähle eine gültige Quelle und Sinusfrequenz."),
    "test_tone_selector_unknown": ("The stored sine frequency is unknown. Choose Analog input or select a sine frequency.",
                                   "Die gespeicherte Sinusfrequenz ist unbekannt. Wähle Analogeingang oder eine Sinusfrequenz."),
    "test_tone_unverified": ("Test tone readback differs. Reconnect and check the source and frequency.",
                              "Der rückgelesene Testton weicht ab. Verbinde erneut und prüfe Quelle und Frequenz."),
    "output": ("Output", "Ausgang"),
    "route": ("Routing", "Zuordnung"),
    "matrix_gain": ("Matrix gain (dB)", "Matrix-Gain (dB)"),
    "gates": ("Input gates", "Eingangsgates"),
    "input_compressors": ("Input compressors", "Eingangskompressoren"),
    "output_compressors": ("Output compressors", "Ausgangskompressoren"),
    "compressor_type": ("Type", "Typ"),
    "compressor_unavailable": ("The stored compressor settings are unavailable.",
                               "Die gespeicherten Kompressorwerte sind nicht verfügbar."),
    "input": ("Input", "Eingang"),
    "hold": ("Hold (ms)", "Haltezeit (ms)"),
    "gate_unavailable": ("The stored gate settings are unavailable.", "Die gespeicherten Gate-Werte sind nicht verfügbar."),
    "gate_short_time": ("Set release and hold to at least 10 ms to apply changes.",
                        "Setze Release und Haltezeit zum Anwenden auf mindestens 10 ms."),
    "limiters": ("Limiters", "Limiter"),
    "limiter_threshold": ("Threshold (dB)", "Schwelle (dB)"),
    "limiter_ratio": ("Ratio", "Ratio"),
    "limiter_attack": ("Attack (ms)", "Attack (ms)"),
    "limiter_release": ("Release (ms)", "Release (ms)"),
    "limiter_knee": ("Knee (dB)", "Knee (dB)"),
    "limiter_outside_range": ("The stored values exceed the editor range.",
                              "Die gespeicherten Werte liegen außerhalb des Einstellbereichs."),
    "band": ("Band", "Band"),
    "q": ("Q", "Q"),
    "gain_db": ("Gain (dB)", "Gain (dB)"),
    "bypass": ("Bypass", "Bypass"),
    "enabled": ("On", "Ein"),
    "disabled": ("Off", "Aus"),
    "delay_ms": ("Delay (ms)", "Delay (ms)"),
    "crossover": ("Crossover", "Frequenzweiche"),
    "high_pass": ("High-pass (HP)", "Hochpass (HP)"),
    "low_pass": ("Low-pass (LP)", "Tiefpass (LP)"),
    "filter_mode": ("Filter type", "Filtertyp"),
    "frequency": ("Frequency (Hz)", "Frequenz (Hz)"),
    "meters_delayed": ("Waiting for fresh levels …", "Warte auf frische Pegel …"),
    "status": ("Status", "Status"),
    "muted": ("Muted", "Stumm"),
    "unmuted": ("Open", "Offen"),
    "read_only": ("Read-only", "Lesemodus"),
    "fir_usb_edit_scope": ("USB · Gain, mute, polarity, delay, HPF/LPF, PEQ",
                           "USB · Gain, Stummschaltung, Polarität, Delay, HPF/LPF, PEQ"),
    "meter_only": ("Live meters · read-only", "Live-Pegel · Lesemodus"),
    "meter_compact_controls": ("Live meters · channel controls", "Live-Pegel · Kanalsteuerung"),
    "mini_simulation": ("Mini preset simulation", "Mini-Preset-Simulation"),
    "mini_simulation_note": ("Changes stay in this simulation until the app closes.",
                            "Änderungen bleiben bis zum Beenden der App in dieser Simulation."),
    "mini_simulation_mute": ("Mute Out1", "Out1 stummschalten"),
    "mini_simulation_name": ("Name (0–14 Windows-1252 bytes)", "Name (0–14 Bytes in Windows-1252)"),
    "mini_unnamed": ("Unnamed preset", "Unbenanntes Preset"),
    "mini_settings": ("Mini USB settings", "Mini-USB-Einstellungen"),
    "mini_channels": ("Channels", "Kanäle"),
    "mini_output_bypass": ("Output bypass", "Ausgangs-Bypass"),
    "mini_directory_name": ("Directory name", "Verzeichnisname"),
    "mini_occupied": ("Occupied", "Belegt"),
    "mini_settings_reading": ("Reading Mini settings …", "Mini-Einstellungen werden gelesen …"),
    "mini_settings_loaded": ("Mini settings read.", "Mini-Einstellungen gelesen."),
    "mini_signal": ("Input signal", "Eingangssignal"),
    "mini_clip": ("Input CLIP", "Eingangs-CLIP"),
    "mini_indicator_on": ("on", "aktiv"),
    "mini_indicator_off": ("off", "inaktiv"),
    "mini_indicator_unknown": ("unknown", "unbekannt"),
    "mini_usb_only": ("Mini DSP meters require a USB connection.", "Mini-DSP-Pegel erfordern eine USB-Verbindung."),
    "disconnected": ("Disconnected", "Getrennt"),
    "edit_interrupted": ("Disconnected during a change. Reconnect to check the stored value.",
                         "Während einer Änderung getrennt. Erneut verbinden und den Wert prüfen."),
    "connecting": ("Connecting …", "Verbindung wird aufgebaut …"),
    "connected": ("Connected", "Verbunden"),
    "applying": ("Applying change …", "Änderung wird übertragen …"),
    "peq_reading": ("Reading EQ bands …", "EQ-Bänder werden gelesen …"),
    "peq_loaded": ("EQ bands loaded.", "EQ-Bänder geladen."),
    "peq_global_bypass": ("Global PEQ bypass · {0}", "Globaler PEQ-Bypass · {0}"),
    "peq_linked": ("Linked channels or invalid link settings prevent PEQ edits.",
                   "Verknüpfte Kanäle oder ungültige Verknüpfungen verhindern die PEQ-Änderung."),
    "peq_unverified": ("The PEQ change could not be verified. Reconnect and check the stored values.",
                       "Die PEQ-Änderung konnte nicht bestätigt werden. Erneut verbinden und die Werte prüfen."),
    "matrix_reading": ("Reading routing matrix …", "Routing-Matrix wird gelesen …"),
    "matrix_loaded": ("Routing matrix loaded.", "Routing-Matrix geladen."),
    "gate_reading": ("Reading input gates …", "Eingangsgates werden gelesen …"),
    "gate_loaded": ("Input gates loaded.", "Eingangsgates geladen."),
    "gate_stale": ("The gate changed on the DSP. Review the current values before applying.",
                   "Das Gate wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Setzen."),
    "compressor_reading": ("Reading compressor settings …", "Kompressorwerte werden gelesen …"),
    "compressor_loaded": ("Compressor settings loaded.", "Kompressorwerte geladen."),
    "compressor_stale": ("The compressor changed on the DSP. Review the current values before applying.",
                         "Der Kompressor wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Setzen."),
    "limiter_reading": ("Reading output limiters …", "Ausgangslimiter werden gelesen …"),
    "dynamics_linked": ("Linked channels or invalid link settings prevent dynamics edits.",
                        "Verknüpfte Kanäle oder ungültige Linkmasken sperren die Dynamikbearbeitung."),
    "dynamics_unverified": ("The dynamics change could not be verified. Reconnect and check the stored values.",
                            "Die Dynamikänderung konnte nicht bestätigt werden. Nach dem erneuten Verbinden die gespeicherten Werte prüfen."),
    "fir_generator_reading": ("Reading FIR generator settings …", "FIR-Generatorwerte werden gelesen …"),
    "fir_generator_loaded": ("FIR generator settings loaded.", "FIR-Generatorwerte geladen."),
    "fir_generator_stale": ("The generator changed on the DSP. Review the current settings before editing.",
                            "Der Generator wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Bearbeiten."),
    "limiter_loaded": ("Output limiters loaded.", "Ausgangslimiter geladen."),
    "limiter_stale": ("The limiter changed on the DSP. Review the current values before applying.",
                      "Der Limiter wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Setzen."),
    "preset_reading": ("Reading preset directory …", "Preset-Liste wird gelesen …"),
    "preset_loaded": ("Preset directory loaded.", "Preset-Liste geladen."),
    "preset_loading": ("Loading and verifying preset …", "Preset wird geladen und geprüft …"),
    "preset_storing": ("Saving and verifying preset …", "Preset wird gespeichert und geprüft …"),
    "preset_stored": ("Stored preset confirmed in the directory.", "Gespeichertes Preset im Verzeichnis bestätigt."),
    "store_unverified": ("The store could not be verified. Reconnect and check the slot and active name.",
                         "Das Speichern konnte nicht bestätigt werden. Erneut verbinden, Platz und aktiven Namen prüfen."),
    "invalid_store_name": ("Enter a name with 1 to 14 printable ASCII characters.",
                           "Gib einen Namen mit 1 bis 14 druckbaren ASCII-Zeichen ein."),
    "store_stale": ("This slot changed. Review the current entry before saving.",
                    "Der Speicherplatz wurde geändert. Prüfe den aktuellen Eintrag vor dem Speichern."),
    "preset_verified": ("Preset loaded and verified.", "Preset geladen und bestätigt."),
    "preset_stale": ("This preset slot changed. Review the current entry before loading.",
                     "Der Speicherplatz wurde geändert. Prüfe den aktuellen Eintrag vor dem Laden."),
    "preset_unverified": ("The preset load could not be verified. Reconnect to check the active settings.",
                          "Das Laden konnte nicht bestätigt werden. Erneut verbinden und den aktiven Stand prüfen."),
    "preset_waiting_for_meter": ("Waiting for a fresh meter sample.", "Warte auf einen frischen Pegelwert."),
    "invalid_preset_slot": ("Invalid preset slot.", "Ungültiger Preset-Speicherplatz."),
    "matrix_unverified": ("The routing change could not be verified. Reconnect and check the stored values.",
                          "Die Routingänderung konnte nicht bestätigt werden. Erneut verbinden und die Werte prüfen."),
    "matrix_invalid_rows": ("Rows with unsupported stored routing or gain values are unavailable.",
                            "Zeilen mit ungültigen gespeicherten Routing- oder Gain-Werten sind gesperrt."),
    "matrix_stale": ("The output changed on the DSP. Review the current values before applying.",
                     "Der Ausgang wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Setzen."),
    "peq_stale": ("The EQ band changed on the DSP. Review the current values before applying.",
                  "Das EQ-Band wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Setzen."),
    "invalid_peq_band": ("Invalid EQ band.", "Ungültiges EQ-Band."),
    "invalid_matrix_output": ("Choose an available output.", "Wähle einen verfügbaren Ausgang."),
    "invalid_matrix_input": ("Choose an available input.", "Wähle einen verfügbaren Eingang."),
    "invalid_route_mask": ("Invalid routing assignment.", "Ungültige Zuordnung."),
    "invalid_matrix_gain": ("Enter a matrix gain from −60 to 0 dB.", "Gib einen Matrix-Gain zwischen −60 und 0 dB ein."),
    "invalid_limiter_output": ("Choose an output for the limiter.", "Wähle einen Ausgang für den Limiter."),
    "invalid_gate_input": ("Choose an input for the gate.", "Wähle einen Eingang für das Gate."),
    "invalid_compressor_channel": ("Choose a channel with a compressor on this model.",
                                   "Wähle einen Kanal mit Kompressor für dieses Modell."),
    "invalid_compressor": (
        "Check threshold (−90 to +20 dB), whole attack (1–999 ms), release (10–3000 ms) and knee (0–12 dB). "
        "For FIR408, select a type and use 19.686266–20160 Hz.",
        "Prüfe Schwelle (−90 bis +20 dB), ganzzahlige Attack (1–999 ms), Release (10–3000 ms) und Knee (0–12 dB). "
        "Wähle beim FIR408 einen Typ und eine Frequenz zwischen 19,686266 und 20160 Hz.",
    ),
    "invalid_gate": ("Check threshold (−90 to 0 dB), attack (1–999 ms), release (10–3000 ms) and hold (10–999 ms).",
                     "Prüfe Schwelle (−90 bis 0 dB), Attack (1–999 ms), Release (10–3000 ms) und Haltezeit (10–999 ms)."),
    "invalid_limiter": ("Check threshold (−90 to +20 dB), attack (1–999 ms), release (10–3000 ms), "
                        "knee (0–12 dB) and ratio. FIR408 knee uses whole dB.",
                        "Prüfe Threshold (−90 bis +20 dB), Attack (1–999 ms), Release (10–3000 ms), "
                        "Knee (0–12 dB) und Ratio. Beim FIR408 ist Knee ganzzahlig."),
    "invalid_peq": ("Check frequency (19.686266–20160 Hz), Q (0.4–128), gain (−12 to +12 dB) and filter type.",
                    "Prüfe Frequenz (19,686266–20160 Hz), Q (0,4–128), Gain (−12 bis +12 dB) und Filtertyp."),
    "change_confirmed": ("Change confirmed.", "Änderung bestätigt."),
    "change_mismatch": ("The DSP returned a different value. The display shows the readback.",
                        "Der DSP meldet einen anderen Wert. Angezeigt wird der zurückgelesene Wert."),
    "invalid_gain": ("Enter a gain from -60 to +12 dB.", "Gib einen Gain zwischen −60 und +12 dB ein."),
    "invalid_channel": ("Invalid channel.", "Ungültiger Kanal."),
    "invalid_mute": ("Invalid mute value.", "Ungültiger Mute-Wert."),
    "invalid_delay": ("Enter a delay from 0 to 680 ms.", "Gib ein Delay zwischen 0 und 680 ms ein."),
    "invalid_polarity": ("Invalid polarity value.", "Ungültige Polarität."),
    "invalid_crossover_frequency": ("Enter a frequency between 19.686266 and 20160 Hz.",
                                    "Gib eine Frequenz zwischen 19,686266 und 20160 Hz ein."),
    "invalid_crossover_pass": ("Invalid crossover filter.", "Ungültiger Crossover-Filter."),
    "invalid_crossover_mode": ("Choose a filter type.", "Wähle einen Filtertyp."),
    "crossover_changed": ("The crossover changed on the DSP. Review the current values before applying.",
                          "Der Crossover wurde am DSP geändert. Prüfe die aktuellen Werte vor dem Setzen."),
    "unknown_setting": ("The channel has no verified starting value.",
                        "Für diesen Kanal fehlt ein bestätigter Ausgangswert."),
    "scalar_changed": ("Channel settings changed. Review the stored values before applying.",
                       "Die Kanaleinstellungen wurden geändert. Prüfe die gespeicherten Werte vor dem Übernehmen."),
    "scalar_linked": ("Linked channels or invalid link settings prevent channel edits.",
                      "Verknüpfte Kanäle oder ungültige Verknüpfungen verhindern die Kanaländerung."),
    "scalar_unverified": ("The channel change could not be verified. Reconnect and check the stored values.",
                          "Die Kanaländerung konnte nicht bestätigt werden. Erneut verbinden und die Werte prüfen."),
    "crossover_linked": ("Linked channels or invalid link settings prevent crossover edits.",
                         "Verknüpfte Kanäle oder ungültige Verknüpfungen verhindern die Änderung der Frequenzweiche."),
    "crossover_unverified": ("The crossover change could not be verified. Reconnect and check the stored values.",
                             "Die Änderung der Frequenzweiche konnte nicht bestätigt werden. Erneut verbinden und die Werte prüfen."),
    "reconnect_required": ("Reconnect to check the stored value.", "Erneut verbinden und den gespeicherten Wert prüfen."),
    "write_unacknowledged": ("The DSP did not confirm the change. Reconnect and check the stored value.",
                             "Der DSP hat die Änderung nicht bestätigt. Erneut verbinden und den Wert prüfen."),
    "readback_failed": ("The DSP acknowledged the change. Reconnect to check the stored value.",
                        "Der DSP hat die Änderung bestätigt. Zum Rücklesen erneut verbinden."),
    "disconnecting": ("Disconnecting …", "Verbindung wird getrennt …"),
    "choose_usb": ("Select a USB DSP.", "Wähle ein USB-DSP-Gerät."),
    "no_usb": ("No compatible USB DSP found.", "Kein kompatibler USB-DSP gefunden."),
    "usb_permission": ("The USB node requires read and write access.",
                       "Das USB-Gerät erfordert Lese- und Schreibzugriff."),
    "unsupported_usb": ("Unsupported USB interface.", "Nicht unterstützte USB-Schnittstelle."),
    "unsupported_usb_request": ("Unsupported USB request.", "Nicht unterstützte USB-Anfrage."),
    "short_usb_write": ("The USB report was incompletely sent.", "Der USB-Bericht wurde unvollständig gesendet."),
    "invalid_address": ("Enter a valid IP address.", "Gib eine gültige IP-Adresse ein."),
    "invalid_port": ("Enter a port from 1 to 65535.", "Gib einen Port von 1 bis 65535 ein."),
    "connect_timeout": ("DSP connection timed out.", "Zeitüberschreitung beim Verbindungsaufbau."),
    "send_timeout": ("DSP request could not be sent in time.", "Die DSP-Anfrage konnte nicht rechtzeitig gesendet werden."),
    "response_timeout": ("DSP response timed out.", "Zeitüberschreitung bei der DSP-Antwort."),
    "link_closed": ("The DSP connection was closed.", "Die DSP-Verbindung wurde geschlossen."),
    "pending_replies": ("The DSP sent incomplete or extra replies.", "Der DSP sendete unvollständige oder zusätzliche Antworten."),
    "unsupported_firmware": ("Unsupported DSP firmware.", "Nicht unterstützte DSP-Firmware."),
    "invalid_frame": ("Invalid DSP response frame.", "Ungültiger DSP-Antwortrahmen."),
    "invalid_block": ("Invalid DSP configuration block.", "Ungültiger DSP-Konfigurationsblock."),
    "configuration_unanswered": ("Three consecutive DSP configuration blocks went unanswered.",
                                 "Drei aufeinanderfolgende DSP-Konfigurationsblöcke blieben unbeantwortet."),
    "configuration_incomplete": ("The DSP configuration remained incomplete after three passes.",
                                 "Die DSP-Konfiguration blieb nach drei Durchläufen unvollständig."),
    "invalid_meter": ("Invalid DSP meter response.", "Ungültige DSP-Pegelantwort."),
    "io_error": ("Communication error.", "Kommunikationsfehler."),
    "access_denied": ("access denied", "kein Zugriff"),
}


@dataclass
class ChannelRow:
    label: tk.StringVar
    gain: tk.StringVar
    mute: tk.StringVar
    level: tk.StringVar
    flags: tk.StringVar
    delay: tk.StringVar
    polarity: tk.StringVar
    fill: tk.DoubleVar
    gain_input: tk.StringVar
    gain_entry: ttk.Entry
    apply_button: ttk.Button
    mute_button: ttk.Button
    widgets: tuple[tuple[int, tk.Widget], ...]


@dataclass(frozen=True)
class ChannelNameEdit:
    value: str
    baseline: bytes


@dataclass(frozen=True)
class FirModeEdit:
    mode: FirMode
    baseline: FirMode


@dataclass(frozen=True)
class ChannelDraft:
    settings: Settings
    delay: str
    polarity: int
    name_baseline: bytes | None
    name: str
    fir_baseline: FirMode | None
    fir_index: int
    pair: CrossoverPair | None
    filters: tuple[tuple[str, str], ...]


class ChannelEditor:
    def __init__(self, controller):
        self.controller = controller
        self.window = tk.Toplevel(controller.root, background="#131b20")
        self.window.withdraw()
        self.window.transient(controller.root)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _event: self.hide())
        self.window.resizable(True, False)
        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)

        controller.label(panel, "channel").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.channel = Combobox(panel, state="readonly", width=22)
        self.channel.grid(row=0, column=1, columnspan=2, sticky="ew")
        self.channel.bind("<<ComboboxSelected>>", lambda _event: self.render(force=True))
        self.name_panel = ttk.Frame(panel)
        self.name_panel.grid(row=1, column=0, columnspan=3, sticky="ew")
        self.name_panel.columnconfigure(1, weight=1)
        self.name_var = tk.StringVar()
        self.name_entry = ttk.Entry(self.name_panel, textvariable=self.name_var, width=15)
        self.name_button = self.add_row(self.name_panel, 0, "channel_name", self.name_entry, self.apply_name)
        self.name_entry.bind("<Return>", lambda _event: self.apply_name())
        controller.label(self.name_panel, "channel_name_hint").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 4),
        )
        self.delay_var = tk.StringVar()
        self.delay = ttk.Entry(panel, textvariable=self.delay_var, width=12)
        self.delay_button = self.add_row(panel, 2, "delay_ms", self.delay, self.apply_delay)
        self.delay.bind("<Return>", lambda _event: self.apply_delay())
        self.polarity = Combobox(panel, width=12)
        self.polarity_button = self.add_row(panel, 3, "polarity", self.polarity, self.apply_polarity)
        self.delay_widgets = tuple(panel.grid_slaves(row=2))
        self.polarity_widgets = tuple(panel.grid_slaves(row=3))
        self.fir_mode_panel = ttk.Frame(panel)
        self.fir_mode_panel.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.fir_mode_panel.columnconfigure(1, weight=1)
        controller.label(self.fir_mode_panel, "fir_mode").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.fir_mode_display = tk.StringVar()
        ttk.Label(self.fir_mode_panel, textvariable=self.fir_mode_display, style="Firmware.TLabel").grid(
            row=1, column=0, sticky="w", pady=(2, 0),
        )
        self.fir_mode_select = Combobox(self.fir_mode_panel, values=("IIR", "FIR"), state="readonly", width=8)
        self.fir_mode_select.grid(row=0, column=1, rowspan=2, sticky="w", padx=(0, 8))
        self.fir_mode_select.bind("<<ComboboxSelected>>", lambda _event: self.update_fir_mode_controls())
        self.fir_mode_button = ttk.Button(self.fir_mode_panel, command=self.apply_fir_mode)
        self.fir_mode_button.grid(row=0, column=2, rowspan=2, sticky="e")
        controller.labels.append((self.fir_mode_button, "apply"))

        self.filters = ttk.Frame(panel)
        self.filters.grid(row=5, column=0, columnspan=3, pady=(12, 6), sticky="ew")
        crossover = controller.label(self.filters, "crossover")
        crossover.configure(image=controller.icons.images["crossover"], compound="left")
        crossover.grid(row=0, column=0, sticky="w", padx=(0, 12))
        controller.label(self.filters, "filter_mode").grid(row=0, column=1, sticky="w", padx=(0, 8))
        controller.label(self.filters, "frequency").grid(row=0, column=2, sticky="w")
        self.modes = []
        self.frequencies = []
        self.filter_buttons = []
        for selected, key in enumerate(("high_pass", "low_pass")):
            row = selected + 1
            controller.label(self.filters, key).grid(row=row, column=0, sticky="w", padx=(0, 12))
            mode = Combobox(self.filters, values=CROSSOVER_MODES, width=10)
            mode.grid(row=row, column=1, sticky="w", padx=(0, 8), pady=3)
            frequency = ttk.Entry(self.filters, width=12)
            frequency.grid(row=row, column=2, sticky="w", padx=(0, 8), pady=3)
            frequency.bind("<Return>", lambda _event, p=selected: self.apply_crossover(p))
            button = ttk.Button(self.filters, command=lambda p=selected: self.apply_crossover(p))
            button.grid(row=row, column=3, sticky="e")
            controller.labels.append((button, "apply"))
            self.modes.append(mode)
            self.frequencies.append(frequency)
            self.filter_buttons.append(button)
        self.link_panel = ttk.Frame(panel)
        self.link_panel.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.link_panel.columnconfigure(1, weight=1)
        controller.label(self.link_panel, "link_group").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.link_value = ttk.Label(self.link_panel, wraplength=265)
        self.link_value.grid(row=0, column=1, sticky="w", padx=(0, 12))
        self.link_button = ttk.Button(self.link_panel, command=self.read_link_groups)
        self.link_button.grid(row=0, column=2, sticky="e")
        controller.labels.append((self.link_button, "link_group_read"))
        ttk.Label(panel, textvariable=controller.status, wraplength=460).grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(10, 0),
        )
        self.lock_reason = ttk.Label(self.link_panel, wraplength=420)
        self.lock_reason.grid(row=1, column=0, columnspan=3, sticky="w", pady=(3, 0))
        overview = ttk.Frame(panel, padding=(16, 0, 0, 0))
        overview.grid(row=0, column=3, rowspan=9, sticky="nsew")
        controller.label(overview, "output_crossovers").pack(anchor="w")
        self.output_table = ttk.Treeview(overview, columns=("output", "high_pass", "low_pass"), show="headings",
                                         selectmode="browse", height=8)
        for key, width in (("output", 120), ("high_pass", 145), ("low_pass", 145)):
            self.output_table.column(key, width=width, anchor="w")
        self.output_table.pack(fill="x", pady=(4, 0))
        self.output_table.bind("<<TreeviewSelect>>", self.select_output)
        self.link_read_pending = False
        self.link_read_generation = 0
        self.drafts = {}
        self.read_only_label = controller.label(panel, "read_only", "Firmware.TLabel")
        self.read_only_label.grid(row=8, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.index = -1
        self.channel_indices: tuple[int, ...] = ()
        self.settings = Settings(None, None)
        self.pair: CrossoverPair | None = None
        self.link_groups: tuple[LinkGroup | None, ...] = ()
        self.name_baseline: bytes | None = None
        self.fir_mode_baseline: FirMode | None = None
        self.name_prefill = ""
        self.name_var.trace_add("write", lambda *_args: self.update_name_controls())

    def add_row(self, panel, row, key, field, command):
        self.controller.label(panel, key).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=(8, 0))
        field.grid(row=row, column=1, sticky="w", padx=(0, 8), pady=(8, 0))
        button = ttk.Button(panel, command=command)
        button.grid(row=row, column=2, sticky="e", pady=(8, 0))
        self.controller.labels.append((button, "apply"))
        return button

    def select_output(self, _event):
        rows = self.output_table.selection()
        if not rows or self.channel.instate(("disabled",)):
            return
        index = int(rows[0])
        if index != self.index and index in self.channel_indices:
            self.channel.current(self.channel_indices.index(index))
            self.render(force=True)

    def render_outputs(self):
        outputs = [i for i in self.channel_indices if i >= FIRST_OUTPUT]
        available = any(crossover_location(self.controller.firmware.get(), i) is not None for i in outputs)
        self.controller._show_cell(self.output_table.master, available)
        if not available:
            return
        for index in outputs:
            pair = self.controller.crossovers[index]
            passes = ("—", "—") if pair is None else tuple(
                f"{CROSSOVER_MODES[p.mode]} · {self.controller.format_number(p.frequency_hz, 2)} Hz" for p in pair
            )
            values = (self.controller.rows[index].label.get(), *passes)
            if self.output_table.exists(str(index)):
                self.output_table.item(str(index), values=values)
            else:
                self.output_table.insert("", "end", iid=str(index), values=values)
        if self.index in outputs:
            if self.output_table.selection() != (str(self.index),):
                self.output_table.selection_set(str(self.index))
        elif self.output_table.selection():
            self.output_table.selection_remove(*self.output_table.selection())

    def change_language(self):
        self.window.title(self.controller.tr("channel_settings"))
        for key in self.output_table["columns"]:
            self.output_table.heading(key, text=self.controller.tr(key))
        if self.index >= 0:
            self.render_outputs()
        polarity = self.polarity.current()
        self.polarity.configure(values=tuple(self.controller.tr(key) for key in
                                             ("polarity_normal", "polarity_inverted")))
        if polarity >= 0:
            self.polarity.current(polarity)

    def show(self):
        if self.controller.channel_editor_available():
            self.channel_indices = meter_channel_indices(self.controller.firmware.get())
            self.channel.configure(values=tuple(self.controller.rows[index].label.get() for index in self.channel_indices))
            if self.window.state() == "withdrawn":
                self.channel.current(0)
                self.render(force=True)
                if self.controller.firmware.get() in CHANNEL_LINK_FIRMWARES:
                    self.read_link_groups(automatic=True)
            self.window.deiconify()
            self.window.lift()
            self.channel.focus_set()

    def hide(self):
        self.window.withdraw()
        self.index = -1
        self.settings = Settings(None, None)
        self.pair = None
        self.link_groups = ()
        self.link_read_generation += 1
        self.link_read_pending = False
        self.drafts.clear()
        self.output_table.delete(*self.output_table.get_children())
        self.load_name(None)
        self.load_fir_mode(None)

    def render(self, *, force=False, changed=None, selected_pass=None, status=None):
        controller = self.controller
        selection = self.channel.current()
        if (not controller.channel_editor_available() or not 0 <= selection < len(self.channel_indices)
                or (self.index < 0 and not force)):
            return
        index = self.channel_indices[selection]
        switching = index != self.index
        if switching and self.index >= 0:
            self.drafts[self.index] = ChannelDraft(
                self.settings, self.delay_var.get(), self.polarity.current(), self.name_baseline, self.name_var.get(),
                self.fir_mode_baseline, self.fir_mode_select.current(), self.pair,
                tuple((mode.get(), frequency.get()) for mode, frequency in zip(self.modes, self.frequencies)),
            )
        draft = self.drafts.get(index) if switching else None
        force = force or switching
        self.index = index
        if force or changed == "name":
            records = controller.channel_name_records
            self.load_name(records[index] if records else None)
            if draft and draft.name_baseline == self.name_baseline:
                self.name_var.set(draft.name)
        if force or changed == "fir_mode":
            self.load_fir_mode(controller.fir_modes[index] if controller.fir_modes else None)
            if draft and draft.fir_baseline == self.fir_mode_baseline and draft.fir_index >= 0:
                self.fir_mode_select.current(draft.fir_index)
        settings = controller.settings[index]
        pair = controller.crossovers[index]
        if force or changed == "delay" or settings.delay_ms != self.settings.delay_ms:
            value = ""
            if settings.delay_ms is not None:
                raw = round(settings.delay_ms * DELAY_STEPS_PER_MS)
                # Keep the same sample when this decimal is sent back to the device.
                rounded_up = ceil(raw * 1_000_000 / DELAY_STEPS_PER_MS) / 1_000_000
                value = controller.format_number(rounded_up, 6).rstrip("0").rstrip(".,")
            self.delay_var.set(draft.delay if draft and draft.settings.delay_ms == settings.delay_ms else value)
        if force or changed == "polarity" or settings.polarity_inverted != self.settings.polarity_inverted:
            if draft and draft.settings.polarity_inverted == settings.polarity_inverted and draft.polarity >= 0:
                self.polarity.current(draft.polarity)
            elif settings.polarity_inverted is None:
                self.polarity.set("")
            else:
                self.polarity.current(int(settings.polarity_inverted))
        if force or pair != self.pair or changed == "crossover":
            for p, (mode, frequency) in enumerate(zip(self.modes, self.frequencies)):
                if (selected_pass is not None and p != selected_pass and status != "crossover_changed"
                        and pair is not None and self.pair is not None and pair[p] == self.pair[p]):
                    continue
                restore = draft and draft.pair and pair and draft.pair[p] == pair[p]
                mode.set(draft.filters[p][0] if restore else "" if pair is None else CROSSOVER_MODES[pair[p].mode])
                frequency.configure(state="normal")
                frequency.delete(0, "end")
                if pair is not None:
                    hz = draft.filters[p][1] if restore else controller.format_number(pair[p].frequency_hz, 2)
                    frequency.insert(0, hz)
        self.settings, self.pair = settings, pair
        self.render_outputs()
        if pair is None:
            self.filters.grid_remove()
        else:
            self.filters.grid()
        self.update_controls()

    def update_controls(self):
        controller = self.controller
        firmware = controller.firmware.get()
        compact = supports_compact_crossover(firmware)
        restricted = firmware in (CLASSIC_READ_ONLY_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE)
        browsable = restricted or controller.mode.get() == "USB"
        read_only = browsable and not controller.fir_usb_editing()
        scalar_editable = self.index >= 0 and controller.can_edit_scalar()
        crossover_editable = self.index >= 0 and controller.can_edit_crossover()
        can_choose = (scalar_editable or crossover_editable
                      or (browsable and self.index >= 0 and controller.channel_editor_available()))
        self.channel.configure(state="readonly" if can_choose else "disabled")
        self.update_name_controls()
        self.update_fir_mode_controls()
        self.update_link_controls()
        delay = scalar_editable and self.settings.delay_ms is not None
        self.delay.configure(state="normal" if delay else "readonly" if read_only else "disabled")
        self.delay_button.configure(state="normal" if delay else "disabled")
        polarity = scalar_editable and not compact and self.settings.polarity_inverted is not None
        self.polarity.configure(state="readonly" if polarity else "disabled")
        self.polarity_button.configure(state="normal" if polarity else "disabled")
        group = self.link_groups[self.index] if self.index >= 0 and self.link_groups else None
        guarded = bool(crossover_link_addresses(firmware, self.index))
        independent = not guarded or (group is not None and group.members == (self.index,))
        for index, (mode, frequency, button) in enumerate(zip(self.modes, self.frequencies, self.filter_buttons)):
            can_write = crossover_editable and independent and self.pair is not None and self.pair[index].writable
            mode.configure(state="readonly" if can_write else "disabled")
            frequency.configure(state="normal" if can_write else "readonly" if read_only else "disabled")
            button.configure(state="normal" if can_write else "disabled")
        for widget in self.delay_widgets:
            visible = (not restricted and (not compact or self.controller.compact_scalar_controls())
                       and (not read_only or widget != self.delay_button))
            self.controller._show_cell(widget, visible)
        for widget in self.polarity_widgets:
            self.controller._show_cell(
                widget, not restricted and not compact and (not read_only or widget != self.polarity_button),
            )
        for button in self.filter_buttons:
            self.controller._show_cell(button, not read_only)
        if read_only:
            self.read_only_label.grid()
        else:
            self.read_only_label.grid_remove()

    def read_link_groups(self, *, automatic=False):
        if not automatic and self.link_button.instate(("disabled",)):
            return
        self.link_read_generation += 1
        self.link_groups = ()
        self.link_read_pending = True
        request = (self.link_read_generation, "link_group_read", automatic)
        if automatic:
            self.update_controls()
            self.controller.commands.put(request)
        else:
            self.controller.queue_edit(request)

    def update_link_controls(self):
        controller = self.controller
        visible = self.index >= 0 and controller.firmware.get() in CHANNEL_LINK_FIRMWARES
        controller._show_cell(self.link_panel, visible)
        can_read = (visible and controller.channel_editor_available()
                    and not controller.change_pending and not controller.meters_delayed)
        self.link_button.configure(state="normal" if can_read and not self.link_read_pending else "disabled")
        group = self.link_groups[self.index] if visible and self.link_groups else None
        if group is None:
            text = controller.tr("link_group_unknown")
        elif len(group.members) == 1:
            text = controller.tr("link_group_independent")
        else:
            text = controller.tr("link_group_members").format(
                owner=CHANNELS[group.owner], members=", ".join(CHANNELS[member] for member in group.members),
            )
        self.link_value.configure(text=controller.tr("link_group_reading") if self.link_read_pending else text)
        firmware = controller.firmware.get()
        guarded = bool(crossover_link_addresses(firmware, self.index))
        locked = visible and guarded and (controller.mode.get() == "LAN" or controller.fir_usb_editing()) and (
            group is None or len(group.members) != 1
        )
        self.lock_reason.configure(text=controller.tr("lock_unknown" if group is None else "lock_linked") if locked else "")
        controller._show_cell(self.lock_reason, locked)

    def load_name(self, raw: bytes | None):
        self.name_baseline = raw
        self.name_prefill = (decode_label(raw) or "") if raw is not None else ""
        self.name_var.set(self.name_prefill)

    def update_name_controls(self):
        visible = self.name_baseline is not None and self.controller.mode.get() == "LAN"
        if visible:
            self.name_panel.grid()
        else:
            self.name_panel.grid_remove()
        editable = visible and self.controller.can_edit() and self.channel.current() == self.index
        self.name_entry.configure(state="normal" if editable else "disabled")
        self.name_button.configure(state="normal" if editable and self.name_var.get() != self.name_prefill else "disabled")

    def apply_name(self):
        if self.name_button.instate(("disabled",)) or self.channel.current() != self.index or self.name_baseline is None:
            return
        value = self.name_var.get()
        try:
            encode_channel_name(value)
        except DspError:
            self.controller.set_status("invalid_channel_name")
            return
        self.controller.queue_edit((self.index, "name", ChannelNameEdit(value, self.name_baseline)))

    def load_fir_mode(self, mode: FirMode | None):
        self.fir_mode_baseline = mode
        if mode is None:
            self.fir_mode_select.set("")
        else:
            self.fir_mode_select.current(FIR_MODES.index(mode))

    def update_fir_mode_controls(self):
        controller = self.controller
        supported = self.index >= FIRST_OUTPUT and controller.firmware.get() == FIR_FIRMWARE
        if supported:
            self.fir_mode_panel.grid()
        else:
            self.fir_mode_panel.grid_remove()
        mode = self.fir_mode_baseline
        self.fir_mode_display.set(controller.tr("fir_mode_unknown") if mode is None else mode.upper())
        show_controls = supported and mode is not None and controller.mode.get() == "LAN"
        for widget in (self.fir_mode_select, self.fir_mode_button):
            if show_controls:
                widget.grid()
            else:
                widget.grid_remove()
        editable = show_controls and controller.can_edit() and self.channel.current() == self.index
        self.fir_mode_select.configure(state="readonly" if editable else "disabled")
        changed = mode is not None and self.fir_mode_select.current() not in (-1, FIR_MODES.index(mode))
        self.fir_mode_button.configure(state="normal" if editable and changed else "disabled")

    def apply_fir_mode(self):
        if (self.fir_mode_button.instate(("disabled",)) or self.channel.current() != self.index
                or self.fir_mode_baseline is None):
            return
        selection = self.fir_mode_select.current()
        if 0 <= selection < len(FIR_MODES):
            edit = FirModeEdit(FIR_MODES[selection], self.fir_mode_baseline)
            self.controller.queue_edit((self.index, "fir_mode", edit))

    def apply_delay(self):
        if self.delay_button.instate(("disabled",)):
            return
        try:
            value = float(self.delay_var.get().strip().replace(",", "."))
            delay_word(value)
        except (ValueError, DspError):
            self.controller.set_status("invalid_delay")
            return
        self.controller.queue_edit((self.index, "delay", value))

    def apply_polarity(self):
        if not self.polarity_button.instate(("disabled",)) and self.polarity.current() >= 0:
            self.controller.queue_edit((self.index, "polarity", self.polarity.current() == 1))

    def apply_crossover(self, selected):
        if (self.pair is None or not self.controller.can_edit_crossover()
                or self.filter_buttons[selected].instate(("disabled",))):
            return
        mode = self.modes[selected].current()
        if mode < 0:
            self.controller.set_status("invalid_crossover_mode")
            return
        try:
            hz = float(self.frequencies[selected].get().strip().replace(",", "."))
            crossover_frequency_word(hz)
        except (ValueError, DspError):
            self.controller.set_status("invalid_crossover_frequency")
            return
        self.controller.queue_edit((self.index, "crossover", CrossoverEdit(selected, hz, mode, self.pair)))


Parameter = Literal[
    "gain", "mute", "delay", "polarity", "name", "fir_mode", "crossover", "link_group_read", "peq_read", "peq_write",
    "link_edit_read", "link_edit_plan", "link_edit_apply", "link_edit_resume",
    "mini_settings_read", "mini_preset_read", "matrix_read", "matrix_write", "preset_read", "preset_recall", "preset_store",
    "gate_read", "gate_write", "compressor_read", "compressor_write", "limiter_read", "limiter_write",
    "fir_generator_read", "fir_generator_write", "fir_export", "test_tone_read", "test_tone_write",
]
Edit = tuple[
    int, Parameter,
    float | bool | ChannelNameEdit | FirModeEdit | CrossoverEdit | PeqEdit | MatrixEdit | PresetSlot | StoreEdit
    | GateEdit | CompressorEdit | LimiterEdit | FirGeneratorEdit | TestToneEdit | LinkEditRequest | LinkEditPlan | None,
]


def run_session(target, stopped: Event, events: SimpleQueue, commands: SimpleQueue[Edit],
                link_store: LinkEditStore) -> None:
    try:
        opener = HidLink.open if target[0] == "USB" else TcpLink.open
        with opener(*target[1:]) as link:
            endpoint = getattr(link, "endpoint", None)
            has_saved_edit = endpoint is not None and link_store.path(endpoint).exists()
            session = DspSession(link, stopped, pending_link_edit=has_saved_edit)
            meters = session.read_meters()
            events.put(("connected", (session.firmware, session.active_preset, session.channel_name_records, session.fir_modes,
                                      session.settings, session.crossovers, meters, session.mini_input_flags,
                                      session.link_edit_endpoint)))

            def show_meter_delay() -> None:
                events.put(("meters_delayed", None))

            while not stopped.is_set():
                try:
                    index, parameter, value = commands.get(timeout=0.2)
                except Empty:
                    if not stopped.is_set():
                        meters = session.read_meters(on_delayed=show_meter_delay)
                        events.put(("meters", (meters, session.mini_input_flags)))
                    continue
                if stopped.is_set():
                    break
                if parameter == "mini_settings_read":
                    events.put(("mini_settings", session.read_mini_settings()))
                    continue
                if parameter == "mini_preset_read":
                    events.put(("mini_directory", session.read_mini_presets()))
                    continue
                if parameter == "preset_read":
                    events.put(("preset_directory", session.read_presets()))
                    continue
                if parameter == "preset_recall":
                    status, slot = session.recall_preset(value)
                    events.put(("preset_recalled", (status, slot, session.active_preset, session.channel_name_records,
                                                    session.fir_modes, session.settings, session.crossovers)))
                    continue
                if parameter == "preset_store":
                    status, slot = session.store_preset(value.slot, value.name, overwrite=value.overwrite)
                    events.put(("preset_stored", (status, slot, session.active_preset)))
                    continue
                if parameter == "name":
                    status = session.set_channel_name(index, value.value, value.baseline)
                    events.put(("name_changed", (index, status, session.channel_name_records,
                                                 session.settings, session.crossovers)))
                    continue
                if parameter == "fir_mode":
                    status = session.set_fir_mode(index, value.mode, value.baseline)
                    events.put(("fir_mode_changed", (index, status, session.fir_modes, session.settings, session.crossovers)))
                    continue
                if parameter == "link_edit_read":
                    events.put(("link_edit_groups", session.read_editable_link_groups()))
                    continue
                if parameter in ("link_edit_plan", "link_edit_apply", "link_edit_resume"):
                    try:
                        if parameter == "link_edit_plan":
                            events.put(("link_edit_prepared", session.plan_link_edit(value.operation, value.selected)))
                        else:
                            groups = session.apply_link_edit(value, resume=parameter == "link_edit_resume")
                            events.put(("link_edit_applied", (groups, session.active_preset, session.channel_name_records,
                                                              session.fir_modes, session.settings, session.crossovers)))
                    except DspError as exc:
                        if exc.code not in ("link_edit_selection", "link_edit_groups_invalid", "link_edit_budget",
                                            "link_edit_stale", "link_edit_device", "preset_waiting_for_meter"):
                            raise
                        events.put(("link_edit_rejected", (exc.code, exc.detail)))
                    continue
                if parameter == "link_group_read":
                    events.put(("link_groups_loaded", (index, session.read_link_groups(), value)))
                    continue
                if parameter == "peq_read":
                    events.put(("peq_loaded", (index, session.read_peq(index))))
                    continue
                if parameter == "peq_write":
                    try:
                        status, actual = session.set_peq(index, value.band, value.values, value.baseline)
                    except DspError as exc:
                        if exc.code != "peq_linked":
                            raise
                        status, actual = "linked", value.baseline
                    events.put(("peq_changed", (index, value.band, status, actual, session.settings, session.crossovers)))
                    continue
                if parameter == "matrix_read":
                    events.put(("matrix_loaded", session.read_matrix()))
                    continue
                if parameter == "matrix_write":
                    if value.input_index is None:
                        status, actual = session.set_route(index, value.value, value.baseline)
                    else:
                        status, actual = session.set_matrix_gain(index, value.input_index, value.value, value.baseline)
                    events.put(("matrix_changed", (index, value, status, actual, session.settings, session.crossovers)))
                    continue
                if parameter == "test_tone_read":
                    events.put(("test_tone_state", ("test_tone_loaded", session.read_test_tone())))
                    continue
                if parameter == "test_tone_write":
                    try:
                        actual = session.set_test_tone(value.source, value.sine_selector)
                        status = "test_tone_verified"
                    except DspError as exc:
                        if exc.code not in ("test_tone_selector_unknown", "invalid_test_tone"):
                            raise
                        status, actual = exc.code, session.test_tone
                    events.put(("test_tone_state", (status, actual)))
                    continue
                if parameter == "gate_read":
                    events.put(("gates_loaded", session.read_gates()))
                    continue
                if parameter == "compressor_read":
                    events.put(("compressors_loaded", session.read_compressors()))
                    continue
                if parameter == "fir_export":
                    try:
                        coefficients = session.read_fir_coefficients(index)
                    except DspError as exc:
                        if exc.code not in ("fir_coefficients_unavailable", "fir_coefficients_incomplete"):
                            raise
                        events.put(("fir_export_error", (exc.code, index)))
                    else:
                        events.put(("fir_coefficients", (index, coefficients)))
                    continue
                if parameter == "fir_generator_read":
                    events.put(("fir_generator_loaded", session.read_fir_generators()))
                    continue
                if parameter == "fir_generator_write":
                    status, actual = session.set_fir_generator(index, value.values, value.baseline)
                    events.put(("fir_generator_changed", (index, status, actual, session.settings, session.crossovers)))
                    continue
                if parameter == "limiter_read":
                    events.put(("limiters_loaded", session.read_limiters()))
                    continue
                if parameter in ("gate_write", "compressor_write", "limiter_write"):
                    editor, write = {
                        "gate_write": ("gate", session.set_gate),
                        "compressor_write": ("compressor", session.set_compressor),
                        "limiter_write": ("limiter", session.set_limiter),
                    }[parameter]
                    try:
                        status, actual = write(index, value.values, value.baseline)
                    except DspError as exc:
                        if exc.code != "dynamics_linked":
                            raise
                        status, actual = "linked", value.baseline
                    events.put((f"{editor}_changed", (index, status, actual, session.settings, session.crossovers)))
                    continue
                try:
                    if parameter == "gain":
                        verified = session.set_gain(index, value)
                    elif parameter == "mute":
                        verified = session.set_mute(index, value)
                    elif parameter == "delay":
                        verified = session.set_delay(index, value)
                    elif parameter == "polarity":
                        verified = session.set_polarity(index, value)
                    else:
                        verified = session.set_crossover(index, value.selected_pass, value.frequency_hz,
                                                         value.mode, value.baseline)
                    status = "change_confirmed" if verified else "change_mismatch"
                except DspError as exc:
                    if exc.code not in ("crossover_changed", "crossover_linked", "scalar_changed", "scalar_linked", "unknown_setting"):
                        raise
                    status = exc.code
                if status == "crossover_linked":
                    events.put(("crossover_links", session.read_link_groups()))
                crossover_pass = value.selected_pass if isinstance(value, CrossoverEdit) else None
                events.put(("changed", (index, parameter, crossover_pass, status,
                                        session.settings, session.crossovers)))
    except InterruptedError:
        pass
    except DspError as exc:
        if not stopped.is_set():
            events.put(("error", (exc.code, exc.detail)))
    except OSError as exc:
        if not stopped.is_set():
            events.put(("error", ("io_error", exc.strerror or str(exc))))
    finally:
        events.put(("finished", None))


class ControllerWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(APP_NAME)
        root.configure(background="#131b20")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.style()
        self.icons = ButtonIcons(root)

        self.language = 0
        self.labels = []
        self.language_choice = tk.StringVar(value="English")
        self.mode = tk.StringVar(value="LAN")
        self.host = tk.StringVar()
        self.port = tk.StringVar(value="9761")
        self.device = tk.StringVar()
        self.firmware = tk.StringVar(value="—")
        self.active_preset: ActivePreset | None = None
        self.preset_text = tk.StringVar()
        self.status = tk.StringVar()
        self.status_code = ("disconnected", "")
        self.devices: dict[str, UsbDevice] = {}
        self.rows: list[ChannelRow] = []
        self.channel_name_records: tuple[bytes | None, ...] = ()
        self.fir_modes: tuple[FirMode | None, ...] = ()
        self.settings: tuple[Settings, ...] = ()
        self.crossovers: tuple[CrossoverPair | None, ...] = ()
        self.meters: tuple[Meter, ...] = ()
        self.mini_input_flags: tuple[bool | None, bool | None] | None = None
        self.meters_delayed = False
        self.events: SimpleQueue = SimpleQueue()
        self.commands: SimpleQueue[Edit] = SimpleQueue()
        self.change_pending = False
        self.stopped = Event()
        self.worker: Thread | None = None
        self.closing = False

        content = ttk.Frame(root, padding=18)
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(2, weight=1)

        header = ttk.Frame(content)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text=APP_NAME, style="Heading.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, textvariable=self.firmware, style="Firmware.TLabel").grid(row=1, column=0, sticky="w")
        self.preset_label = ttk.Label(header, textvariable=self.preset_text, style="Firmware.TLabel")
        self.preset_label.grid(row=1, column=1, columnspan=2, sticky="e")
        self.presets = PresetEditor(self)
        self.presets_button = ttk.Button(header, command=self.presets.show)
        self.presets_button.grid(row=1, column=3, padx=(8, 0), sticky="e")
        self.labels.append((self.presets_button, "presets"))
        self.fir_export = FirExportDialog(self)
        self.fir_export_button = ttk.Button(header, command=self.fir_export.show)
        self.fir_export_button.grid(row=1, column=4, padx=(8, 0), sticky="e")
        self.labels.append((self.fir_export_button, "fir_export"))
        self.label(header, "language").grid(row=0, column=1, padx=(0, 8), sticky="e")
        language = Combobox(header, textvariable=self.language_choice, values=("English", "Deutsch"),
                           state="readonly", width=10)
        language.grid(row=0, column=2, sticky="e")
        language.bind("<<ComboboxSelected>>", self.change_language)

        connection = ttk.Frame(content, style="Panel.TFrame", padding=12)
        connection.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        connection.columnconfigure(1, weight=1)
        self.label(connection, "connection", "Panel.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.mode_box = Combobox(connection, textvariable=self.mode, values=("LAN", "USB"),
                                 state="readonly", width=9)
        self.mode_box.grid(row=1, column=0, sticky="w", padx=(0, 10))
        self.mode_box.bind("<<ComboboxSelected>>", self.change_mode)

        self.host_label = self.label(connection, "address", "Panel.TLabel")
        self.host_label.grid(row=0, column=1, sticky="w", padx=(0, 10))
        self.host_entry = ttk.Entry(connection, textvariable=self.host)
        self.host_entry.grid(row=1, column=1, sticky="ew", padx=(0, 10))
        self.host_entry.bind("<Return>", self.toggle_connection)
        self.port_label = self.label(connection, "port", "Panel.TLabel")
        self.port_label.grid(row=0, column=2, sticky="w", padx=(0, 10))
        self.port_entry = ttk.Entry(connection, textvariable=self.port, width=7)
        self.port_entry.grid(row=1, column=2, sticky="w", padx=(0, 10))
        self.port_entry.bind("<Return>", self.toggle_connection)

        self.usb_label = self.label(connection, "device", "Panel.TLabel")
        self.usb_label.grid(row=0, column=1, sticky="w", padx=(0, 10))
        self.usb_box = Combobox(connection, textvariable=self.device, state="readonly")
        self.usb_box.grid(row=1, column=1, sticky="ew", padx=(0, 10))
        self.usb_box.bind("<<ComboboxSelected>>", self.select_device)
        self.refresh_button = self.icon_button(connection, "refresh", self.refresh_usb)
        self.refresh_button.grid(row=1, column=2, sticky="w", padx=(0, 10))
        self.connect_button = ttk.Button(connection, command=self.toggle_connection, style="Accent.TButton")
        self.connect_button.grid(row=1, column=3, sticky="ew")

        table = ttk.Frame(content, style="Panel.TFrame", padding=(12, 8))
        table.grid(row=2, column=0, sticky="nsew")
        table.columnconfigure(4, weight=1)
        self.mini_status = ttk.Label(table, style="Panel.TLabel")
        self.mini_status.grid(row=1, column=0, columnspan=9, sticky="w", pady=(0, 4))
        self.mini_status.grid_remove()
        headings = ("channel", "gain", "edit_gain", "mute", "level", None, "status", "delay", "polarity")
        self.channel_headings = []
        for column, key in enumerate(headings):
            if key is None:
                continue
            heading = self.label(table, key, "TableHeader.TLabel")
            heading.grid(row=0, column=column, sticky="w", pady=(0, 5), padx=(0, 10))
            self.channel_headings.append((column, heading))
        for index, name in enumerate(CHANNELS, 1):
            if index == 5:
                ttk.Separator(table).grid(row=index * 2 - 1, column=0, columnspan=9, sticky="ew", pady=3)
            self.add_channel(table, index * 2, name)

        footer = ttk.Frame(content)
        footer.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        footer.columnconfigure(0, weight=1)
        status_label = ttk.Label(footer, textvariable=self.status, wraplength=520)
        status_label.grid(row=1, column=0, columnspan=6, sticky="w", pady=(4, 0))
        self.mode_note = ttk.Label(footer)
        self.mode_note.grid(row=1, column=7, sticky="e", pady=(4, 0))
        self.simulation_view = MiniPresetSimulationView(self)
        self.simulation_button = ttk.Button(footer, command=self.simulation_view.show)
        self.simulation_button.grid(row=0, column=1, sticky="e")
        self.labels.append((self.simulation_button, "mini_simulation"))
        self.channel_links = LinkGroupEditor(self)
        self.channel_links_button = ttk.Button(footer, command=self.channel_links.show)
        self.channel_links_button.grid(row=0, column=0, sticky="e", padx=(0, 8))
        self.labels.append((self.channel_links_button, "channel_links"))
        self.mini_settings = MiniSettingsView(self)
        self.mini_button = ttk.Button(footer, command=self.mini_settings.show)
        self.mini_button.grid(row=0, column=1, sticky="e")
        self.labels.append((self.mini_button, "mini_settings"))
        self.editor = ChannelEditor(self)
        self.editor_button = self.icon_button(footer, "channel_settings", self.editor.show)
        self.editor_button.grid(row=0, column=2, padx=(8, 0), sticky="e")
        self.equalizer = EqualizerEditor(self)
        self.eq_button = self.icon_button(footer, "equalizer", self.equalizer.show)
        self.eq_button.grid(row=0, column=3, padx=(8, 0), sticky="e")
        self.routing = RoutingEditor(self)
        self.routing_button = self.icon_button(footer, "routing_matrix", self.routing.show)
        self.routing_button.grid(row=0, column=4, padx=(8, 0), sticky="e")
        self.gates = GateEditor(self)
        self.gates_button = ttk.Button(footer, command=self.gates.show)
        self.gates_button.grid(row=0, column=5, padx=(8, 0), sticky="e")
        self.labels.append((self.gates_button, "gates"))
        self.compressors = CompressorEditor(self)
        self.compressors_button = ttk.Button(footer, command=self.compressors.show)
        self.compressors_button.grid(row=0, column=6, padx=(8, 0), sticky="e")
        self.limiters = LimiterEditor(self)
        self.limiters_button = ttk.Button(footer, command=self.limiters.show)
        self.limiters_button.grid(row=0, column=7, padx=(8, 0), sticky="e")
        self.labels.append((self.limiters_button, "limiters"))
        self.fir_generator = FirGeneratorEditor(self)
        self.fir_generator_button = ttk.Button(footer, command=self.fir_generator.show)
        self.fir_generator_button.grid(row=1, column=6, padx=(8, 0), pady=(4, 0), sticky="e")
        self.labels.append((self.fir_generator_button, "fir_generator"))
        self.test_tone = TestToneEditor(self)
        self.test_tone_button = ttk.Button(footer, command=self.test_tone.show)
        self.test_tone_button.grid(row=1, column=6, padx=(8, 0), pady=(4, 0), sticky="e")
        self.labels.append((self.test_tone_button, "test_tone"))

        self.change_mode()
        self.change_language()
        root.update_idletasks()
        footer.rowconfigure(1, minsize=status_label.winfo_reqheight() * 2)
        root.update_idletasks()
        root.minsize(max(790, root.winfo_reqwidth()), root.winfo_reqheight())
        self.poll_after = self.root.after(33, self.poll_events)

    def style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background="#131b20", foreground="#edf5f3", font=("TkDefaultFont", 10))
        style.configure("Heading.TLabel", font=("TkDefaultFont", 17, "bold"))
        style.configure("Firmware.TLabel", foreground="#75d3bd")
        for widget in ("Panel.TFrame", "Panel.TLabel", "TableHeader.TLabel", "Channel.TLabel"):
            style.configure(widget, background="#1d282f")
        style.configure("Treeview", background="#1d282f", fieldbackground="#1d282f")
        style.configure("TableHeader.TLabel", foreground="#a9bfca", font=("TkDefaultFont", 10, "bold"))
        self.channel_font = font.nametofont("TkFixedFont", root=self.root).copy()
        self.channel_font.configure(size=10, weight="bold")
        style.configure("Channel.TLabel", foreground="#a9e1d4", font=self.channel_font)
        style.configure("TEntry", fieldbackground="#10191f", foreground="#edf5f3", insertcolor="#edf5f3")
        style.configure("TCombobox", fieldbackground="#10191f", foreground="#edf5f3")
        style.map("TCombobox", fieldbackground=[("readonly", "#10191f")],
                  selectbackground=[("readonly", "#10191f")], selectforeground=[("readonly", "#edf5f3")])
        style.configure("TButton", background="#2b3c44", padding=(10, 5))
        style.map("TButton", background=[("active", "#3c5058")])
        style.configure("Channel.TButton", padding=(6, 1))
        style.map("Channel.TButton", foreground=[("disabled", "#a9bfca")])
        style.configure("Muted.TButton", background="#623b3e", padding=(6, 1))
        style.map("Muted.TButton", background=[("active", "#7a4a4e")],
                  foreground=[("disabled", "#ead4d4")])
        style.configure("Accent.TButton", background="#2d6d64", padding=(14, 5))
        style.map("Accent.TButton", background=[("active", "#387f72")])
        style.configure("Meter.Horizontal.TProgressbar", troughcolor="#111a1e", background="#58b39b",
                        lightcolor="#58b39b", darkcolor="#58b39b", bordercolor="#111a1e", thickness=9)

    def icon_button(self, parent, key, command):
        images = self.icons.images[key]
        if key == "refresh":
            button = SymbolButton(parent, image=images, command=command)
        else:
            button = ttk.Button(parent, image=images, compound="left", command=command)
        self.labels.append((button, key))
        return button

    def label(self, parent, key, style="TLabel"):
        widget = ttk.Label(parent, style=style)
        self.labels.append((widget, key))
        return widget

    def add_channel(self, table, row, name):
        index = len(self.rows)
        gain, mute, level, flags, delay, polarity = (tk.StringVar(value="—") for _ in range(6))
        fill = tk.DoubleVar()
        gain_input = tk.StringVar()
        label = tk.StringVar(value=name)
        ttk.Label(table, textvariable=label, style="Channel.TLabel", width=16).grid(
            row=row, column=0, sticky="w", pady=2,
        )
        for column, var, width in ((1, gain, 10), (5, level, 11), (6, flags, 10),
                                   (7, delay, 10), (8, polarity, 10)):
            ttk.Label(table, textvariable=var, style="Panel.TLabel", width=width).grid(
                row=row, column=column, sticky="w", padx=(0, 6),
            )
        editor = ttk.Frame(table, style="Panel.TFrame")
        editor.grid(row=row, column=2, sticky="w", padx=(0, 10), pady=1)
        gain_entry = ttk.Entry(editor, textvariable=gain_input, width=7)
        gain_entry.pack(side="left", padx=(0, 4))
        gain_entry.bind("<Return>", lambda _event: self.apply_gain(index))
        apply_button = ttk.Button(editor, style="Channel.TButton", command=lambda: self.apply_gain(index))
        apply_button.pack(side="left")
        self.labels.append((apply_button, "apply"))
        mute_button = ttk.Button(table, textvariable=mute, width=8, style="Channel.TButton",
                                 command=lambda: self.toggle_mute(index))
        mute_button.grid(row=row, column=3, sticky="w", padx=(0, 10))
        ttk.Progressbar(table, variable=fill, maximum=60, style="Meter.Horizontal.TProgressbar").grid(
            row=row, column=4, sticky="ew", padx=(0, 10),
        )
        self.rows.append(ChannelRow(
            label=label, gain=gain, mute=mute, level=level, flags=flags,
            delay=delay, polarity=polarity, fill=fill,
            gain_input=gain_input, gain_entry=gain_entry, apply_button=apply_button, mute_button=mute_button,
            widgets=tuple((int(widget.grid_info()["column"]), widget) for widget in table.grid_slaves(row=row)),
        ))

    def tr(self, key):
        return TEXT[key][self.language]

    def change_language(self, _event=None):
        self.language = int(self.language_choice.get() == "Deutsch")
        for widget, key in self.labels:
            widget.configure(text=self.tr(key))
        self.channel_links.change_language()
        self.mini_settings.change_language()
        self.simulation_view.change_language()
        self.editor.change_language()
        self.equalizer.change_language()
        self.routing.change_language()
        self.gates.change_language()
        self.compressors.change_language()
        self.limiters.change_language()
        self.fir_generator.change_language()
        self.test_tone.change_language()
        self.fir_export.change_language()
        self.presets.change_language()
        if self.mode.get() == "USB" and self.worker is None:
            self.refresh_usb()
        self.set_status(*self.status_code)
        self.render_active_preset()
        self.render_channels()
        self.update_controls()

    def set_status(self, code, detail=""):
        self.status_code = (code, detail)
        self.status.set(self.tr(code) + (f" ({detail})" if detail else ""))

    def change_mode(self, _event=None):
        usb = self.mode.get() == "USB"
        lan_widgets = (self.host_label, self.host_entry, self.port_label, self.port_entry)
        usb_widgets = (self.usb_label, self.usb_box, self.refresh_button)
        for widget in usb_widgets if usb else lan_widgets:
            widget.grid()
        for widget in lan_widgets if usb else usb_widgets:
            widget.grid_remove()
        if usb:
            self.refresh_usb()
        else:
            self.set_status("disconnected")
            self.update_controls()

    def refresh_usb(self):
        selected = self.devices.get(self.device.get())
        try:
            devices = list_usb_devices()
        except OSError as exc:
            self.devices = {}
            self.device.set("")
            self.usb_box.configure(values=())
            self.set_status("io_error", exc.strerror or str(exc))
            self.update_controls()
            return
        self.devices = {}
        for device in devices:
            label = f"{device.name} ({device.path})"
            if not device.accessible:
                label += f" · {self.tr('access_denied')}"
            self.devices[label] = device
        self.usb_box.configure(values=list(self.devices))
        preferred = next((label for label, device in self.devices.items()
                          if selected and device.path == selected.path), "")
        if not preferred and len(devices) == 1:
            preferred = next(iter(self.devices))
        self.device.set(preferred)
        self.select_device()

    def select_device(self, _event=None):
        selected = self.devices.get(self.device.get())
        if selected:
            self.set_status("disconnected" if selected.accessible else "usb_permission")
        else:
            self.set_status("choose_usb" if self.devices else "no_usb")
        self.update_controls()

    def update_controls(self):
        busy = self.worker is not None
        note = ""
        if self.channel_links.available() and self.channel_links.saved is not None and not self.meters_delayed:
            note = self.tr("link_edit_saved_note")
        elif self.firmware.get() == FIR_LINK_READ_ONLY_FIRMWARE and not self.meters_delayed:
            note = self.tr("read_only")
        elif is_meter_only_firmware(self.firmware.get()) and not self.meters_delayed:
            note = self.tr("meter_compact_controls" if self.compact_scalar_controls() else "meter_only")
        elif self.meters_delayed:
            note = self.tr("meters_delayed")
        elif self.mode.get() == "USB":
            note = self.tr("fir_usb_edit_scope" if self.fir_usb_editing() else "read_only")
        self.mode_note.configure(text=note)
        self.connect_button.configure(text=self.tr("disconnect" if busy else "connect"))
        selected = self.devices.get(self.device.get())
        can_connect = self.mode.get() == "LAN" or (selected is not None and selected.accessible)
        enabled = not self.stopped.is_set() if busy else can_connect
        self.connect_button.configure(state="normal" if enabled else "disabled")
        self.mode_box.configure(state="disabled" if busy else "readonly")
        self.usb_box.configure(state="disabled" if busy or not self.devices else "readonly")
        for widget in (self.host_entry, self.port_entry, self.refresh_button):
            widget.configure(state="disabled" if busy else "normal")

        can_edit = self.can_edit_scalar()
        for index, row in enumerate(self.rows):
            gain = can_edit and self.settings[index].gain_db is not None
            gain_state = "normal" if gain else "disabled"
            row.gain_entry.configure(state=gain_state)
            row.apply_button.configure(state=gain_state)
            mute = can_edit and self.settings[index].muted is not None
            row.mute_button.configure(state="normal" if mute else "disabled")
        self._show_cell(self.simulation_button, not busy)
        if busy:
            self.simulation_view.hide()
        self._show_cell(self.channel_links_button, self.channel_links.available())
        self.channel_links_button.configure(state="normal" if self.channel_links.ready() else "disabled")
        self.channel_links.update_controls()
        self._show_cell(self.mini_button, self.mini_settings.available())
        self.mini_button.configure(state="normal" if self.mini_settings.can_read() else "disabled")
        if not self.mini_settings.available():
            self.mini_settings.hide()
        self.mini_settings.update_controls()
        if self.channel_editor_available():
            self.editor_button.grid()
        else:
            self.editor_button.grid_remove()
            self.editor.hide()
        if self.peq_controls():
            self.eq_button.grid()
        else:
            self.eq_button.grid_remove()
            self.equalizer.hide()
        if self.matrix_controls():
            self.routing_button.grid()
        else:
            self.routing_button.grid_remove()
            self.routing.hide()
        if self.dynamics_controls():
            self.gates_button.grid()
            self.compressors_button.grid()
            self.limiters_button.grid()
        else:
            self.gates_button.grid_remove()
            self.gates.hide()
            self.compressors_button.grid_remove()
            self.compressors.hide()
            self.limiters_button.grid_remove()
            self.limiters.hide()
        state = "normal" if self.can_request_settings() else "disabled"
        self.eq_button.configure(state="normal" if self.can_request_peq() else "disabled")
        self.routing_button.configure(state="normal" if self.can_request_matrix() else "disabled")
        dynamics_state = "normal" if self.can_request_dynamics() else "disabled"
        self.gates_button.configure(state=dynamics_state)
        self.compressors_button.configure(state=dynamics_state, text=self.compressors.title())
        self.limiters_button.configure(state=dynamics_state)
        if self.firmware.get() == FIR_FIRMWARE and self.channel_controls():
            self.fir_generator_button.grid()
        else:
            self.fir_generator_button.grid_remove()
            self.fir_generator.hide()
        self.fir_generator_button.configure(state=state)
        if self.test_tone_controls():
            self.test_tone_button.grid()
        else:
            self.test_tone_button.grid_remove()
            self.test_tone.hide()
        self.test_tone_button.configure(state="normal" if self.can_request_test_tone() else "disabled")
        if self.fir_export.available():
            self.fir_export_button.grid()
        else:
            self.fir_export_button.grid_remove()
            self.fir_export.hide()
        self.fir_export_button.configure(state=state)
        if self.mode.get() == "LAN" and self.channel_controls():
            self.presets_button.grid()
        else:
            self.presets_button.grid_remove()
            self.presets.hide()
        self.presets_button.configure(state="normal" if self.can_request_presets() else "disabled")
        self.editor.update_controls()
        self.equalizer.update_controls()
        self.routing.update_controls()
        self.gates.update_controls()
        self.compressors.update_controls()
        self.limiters.update_controls()
        self.fir_generator.update_controls()
        self.test_tone.update_controls()
        self.fir_export.update_controls()
        self.presets.update_controls()

    def channel_controls(self):
        return (bool(self.settings) and not self.stopped.is_set()
                and not is_meter_only_firmware(self.firmware.get()))

    def channel_editor_available(self):
        firmware = self.firmware.get()
        return self.channel_controls() or (
            not self.stopped.is_set() and bool(self.settings) and (
                firmware in (CLASSIC_READ_ONLY_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE) or (
                    supports_compact_crossover(firmware) and (any(self.crossovers) or self.compact_scalar_controls())
                )
            )
        )

    def can_edit_crossover(self):
        return self.can_edit_channel_parameters() or (
            self.mode.get() == "LAN" and supports_compact_crossover(self.firmware.get())
            and self.channel_editor_available() and not self.change_pending and not self.meters_delayed
        )

    def can_request_settings(self):
        return self.channel_controls() and not self.change_pending and not self.meters_delayed

    def peq_controls(self):
        return self.channel_controls() or (
            self.mode.get() == "LAN" and supports_compact_peq(self.firmware.get())
            and bool(self.settings) and not self.stopped.is_set()
        )

    def can_request_peq(self):
        return self.peq_controls() and not self.change_pending and not self.meters_delayed

    def can_edit_peq(self):
        return (self.mode.get() == "LAN" or self.fir_usb_editing()) and self.can_request_peq()

    def matrix_controls(self):
        return self.channel_controls() or (
            self.mode.get() == "LAN" and supports_compact_matrix(self.firmware.get())
            and bool(self.settings) and not self.stopped.is_set()
        )

    def can_request_matrix(self):
        return self.matrix_controls() and not self.change_pending and not self.meters_delayed

    def can_edit_matrix(self):
        return self.mode.get() == "LAN" and self.can_request_matrix()

    def dynamics_controls(self):
        firmware = self.firmware.get()
        return self.channel_controls() or (
            bool(self.settings) and not self.stopped.is_set() and (
                firmware == CLASSIC_READ_ONLY_FIRMWARE
                or (self.mode.get() == "LAN" and firmware in COMPACT_METER_LAYOUTS)
            )
        )

    def dynamics_read_only(self):
        return self.mode.get() != "LAN" or self.firmware.get() == CLASSIC_READ_ONLY_FIRMWARE

    def can_request_dynamics(self):
        return self.dynamics_controls() and not self.change_pending and not self.meters_delayed

    def can_edit_dynamics(self):
        return not self.dynamics_read_only() and self.can_request_dynamics()

    def test_tone_controls(self):
        return (
            supports_test_tone_read(self.firmware.get(), usb=self.mode.get() != "LAN")
            and bool(self.settings) and not self.stopped.is_set()
        )

    def test_tone_read_only(self):
        return not supports_test_tone_write(self.firmware.get(), usb=self.mode.get() != "LAN")

    def can_request_test_tone(self):
        return self.test_tone_controls() and not self.change_pending and not self.meters_delayed

    def can_request_presets(self):
        return self.mode.get() == "LAN" and self.can_request_settings()

    def can_edit(self):
        return self.mode.get() == "LAN" and self.can_request_settings()

    def fir_usb_editing(self):
        return self.mode.get() == "USB" and self.firmware.get() == FIR_FIRMWARE

    def can_edit_channel_parameters(self):
        return self.can_edit() or (self.fir_usb_editing() and self.can_request_settings())

    def compact_scalar_controls(self):
        return (self.mode.get() == "LAN" and supports_compact_scalars(self.firmware.get())
                and bool(self.settings) and not self.stopped.is_set())

    def can_edit_scalar(self):
        return self.can_edit_channel_parameters() or (
            self.compact_scalar_controls() and not self.change_pending and not self.meters_delayed
        )

    def apply_gain(self, index):
        if not self.can_edit_scalar() or self.settings[index].gain_db is None:
            return
        try:
            value = float(self.rows[index].gain_input.get().strip().replace(",", "."))
            gain_word(value)
        except (ValueError, DspError):
            self.set_status("invalid_gain")
            return
        self.queue_edit((index, "gain", value))

    def toggle_mute(self, index):
        if self.can_edit_scalar() and self.settings[index].muted is not None:
            self.queue_edit((index, "mute", not self.settings[index].muted))

    def queue_edit(self, edit: Edit):
        self.change_pending = True
        if edit[1] == "mini_settings_read":
            self.set_status("mini_settings_reading")
        elif edit[1] in ("preset_read", "mini_preset_read"):
            self.set_status("preset_reading")
        elif edit[1] == "preset_recall":
            self.set_status("preset_loading", edit[2].label)
        elif edit[1] == "preset_store":
            self.set_status("preset_storing", edit[2].slot.label)
        elif edit[1] == "matrix_read":
            self.set_status("matrix_reading")
        elif edit[1] == "test_tone_read":
            self.set_status("test_tone_reading")
        elif edit[1] in ("link_group_read", "link_edit_read"):
            self.set_status("link_group_reading")
        elif edit[1] == "link_edit_plan":
            self.set_status("link_edit_planning")
        elif edit[1] in ("link_edit_apply", "link_edit_resume"):
            self.set_status("link_edit_applying")
        elif edit[1] == "test_tone_write":
            self.set_status("test_tone_applying")
        elif edit[1] == "gate_read":
            self.set_status("gate_reading")
        elif edit[1] == "compressor_read":
            self.set_status("compressor_reading")
        elif edit[1] == "limiter_read":
            self.set_status("limiter_reading")
        elif edit[1] == "fir_generator_read":
            self.set_status("fir_generator_reading")
        elif edit[1] == "fir_export":
            self.set_status("fir_export_reading", CHANNELS[edit[0]])
        else:
            self.set_status("peq_reading" if edit[1] == "peq_read" else "applying", CHANNELS[edit[0]])
        self.update_controls()
        self.commands.put(edit)

    def toggle_connection(self, _event=None):
        if self.worker is not None:
            if self.status_code[0] in (
                "peq_reading", "matrix_reading", "preset_reading", "gate_reading", "compressor_reading", "limiter_reading",
                "fir_generator_reading", "fir_export_reading", "fir_export_choose_file", "test_tone_reading",
                "link_group_reading", "mini_settings_reading", "link_edit_planning",
            ):
                self.change_pending = False
            self.stopped.set()
            self.set_status("disconnecting")
            self.update_controls()
            return

        if self.mode.get() == "USB":
            selected = self.devices.get(self.device.get())
            if selected is None or not selected.accessible:
                self.select_device()
                return
            target = ("USB", selected.path)
        else:
            try:
                port = int(self.port.get())
            except ValueError:
                self.set_status("invalid_port")
                return
            target = ("LAN", self.host.get().strip(), port)

        self.stopped.clear()
        self.set_status("connecting")
        self.commands = SimpleQueue()
        self.worker = Thread(target=run_session, args=(target, self.stopped, self.events, self.commands, self.channel_links.store), daemon=True)
        self.worker.start()
        self.update_controls()

    def poll_events(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "finished":
                    self.worker = None
                    self.firmware.set("—")
                    self.active_preset = None
                    self.render_active_preset()
                    self.settings = self.crossovers = self.meters = self.fir_modes = ()
                    self.mini_input_flags = None
                    self.meters_delayed = False
                    edit_interrupted = self.change_pending and self.stopped.is_set()
                    link_edit_interrupted = edit_interrupted and self.channel_links.saved is not None
                    self.channel_links.disconnected()
                    self.change_pending = False
                    self.set_channel_labels()
                    for row in self.rows:
                        row.gain_input.set("")
                    self.render_channels()
                    if self.closing:
                        self.root.destroy()
                        return
                    if self.stopped.is_set():
                        status = "edit_interrupted" if edit_interrupted else "disconnected"
                        self.set_status("link_edit_interrupted" if link_edit_interrupted else status)
                    self.update_controls()
                elif not self.stopped.is_set():
                    if kind == "connected":
                        (firmware, self.active_preset, records, self.fir_modes,
                         self.settings, self.crossovers, self.meters, self.mini_input_flags, endpoint) = data
                        self.firmware.set(firmware)
                        self.channel_links.connected(endpoint)
                        self.render_active_preset()
                        self.set_channel_labels(records)
                        self.set_status("connected")
                        for index in range(len(self.rows)):
                            self.reset_gain_input(index)
                        self.render_channels()
                        self.update_controls()
                    elif kind in ("mini_settings", "mini_directory"):
                        self.change_pending = False
                        view = self.mini_settings
                        if kind == "mini_settings":
                            for i, name in enumerate(data.names):
                                self.rows[i].label.set(f"{CHANNELS[i]} · {name}" if name else CHANNELS[i])
                        else:
                            self.active_preset = data.active
                            self.render_active_preset()
                        self.set_status("mini_settings_loaded" if kind == "mini_settings" else "preset_loaded")
                        if view.window.state() != "withdrawn":
                            if kind == "mini_settings":
                                view.state = data
                            else:
                                view.directory = data
                            view.render()
                            view.read_if_missing()
                        self.update_controls()
                    elif kind == "name_changed":
                        index, status, records, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.set_channel_labels(records)
                        self.refresh_channel_selectors()
                        self.set_status("name_" + status, CHANNELS[index])
                        self.render_channels()
                        self.editor.render(changed="name" if index == self.editor.index else None)
                        self.update_controls()
                    elif kind == "fir_mode_changed":
                        index, status, self.fir_modes, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.set_status("fir_mode_" + status, CHANNELS[index])
                        self.render_channels()
                        self.editor.render(changed="fir_mode" if index == self.editor.index else None)
                        self.update_controls()
                    elif kind == "changed":
                        index, parameter, selected_pass, status, self.settings, self.crossovers = data
                        self.change_pending = False
                        if parameter == "gain":
                            self.reset_gain_input(index)
                        self.set_status(status, CHANNELS[index])
                        self.render_channels()
                        changed = index == self.editor.index
                        self.editor.render(changed=parameter if changed else None,
                                           selected_pass=selected_pass if changed else None, status=status)
                        self.update_controls()
                    elif kind in ("link_edit_groups", "link_edit_prepared", "link_edit_rejected", "link_edit_applied"):
                        self.change_pending = False
                        if kind == "link_edit_groups":
                            self.channel_links.render_groups(data)
                            self.set_status("link_group_loaded")
                        elif kind == "link_edit_prepared":
                            if (self.channel_links.window.state() != "withdrawn"
                                    and set(self.channel_links.selected()) == set(data.edit.request.selected)):
                                self.channel_links.preview = data
                                self.set_status("link_edit_prepared")
                            else:
                                self.set_status("link_group_loaded")
                        elif kind == "link_edit_rejected":
                            self.set_status(*data)
                        else:
                            groups, *configuration = data
                            if self.firmware.get() in MINI_FIRMWARE:
                                self.mini_settings.hide()
                            else:
                                self.apply_recalled_configuration(*configuration)
                            self.channel_links.render_groups(groups)
                            if self.channel_links.remove_saved():
                                self.set_status("link_edit_applied")
                        self.update_controls()
                    elif kind == "link_groups_loaded":
                        generation, groups, automatic = data
                        if not automatic:
                            self.change_pending = False
                            self.set_status("link_group_loaded")
                        if self.editor.index >= 0 and generation == self.editor.link_read_generation:
                            self.editor.link_read_pending = False
                            self.editor.link_groups = groups
                        self.update_controls()
                    elif kind == "crossover_links":
                        if self.editor.index >= 0:
                            self.editor.link_groups = data
                        self.update_controls()
                    elif kind == "peq_loaded":
                        index, bands = data
                        self.change_pending = False
                        self.equalizer.show_bands(index, bands)
                        self.set_status("peq_loaded", CHANNELS[index])
                        self.update_controls()
                    elif kind == "peq_changed":
                        index, band, status, actual, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.equalizer.show_readback(index, band, actual)
                        result = {"verified": "change_confirmed", "mismatch": "change_mismatch",
                                  "stale": "peq_stale", "linked": "peq_linked"}
                        self.set_status(result[status], f"{CHANNELS[index]} · PEQ{band + 1}")
                        self.render_channels()
                        self.editor.render()
                        self.update_controls()
                    elif kind == "matrix_loaded":
                        self.change_pending = False
                        self.routing.show_rows(data)
                        self.set_status("matrix_loaded")
                        self.update_controls()
                    elif kind == "matrix_changed":
                        index, edit, status, actual, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.routing.show_readback(index, edit, status, actual)
                        result = {"verified": "change_confirmed", "mismatch": "change_mismatch", "stale": "matrix_stale"}
                        detail = CHANNELS[index]
                        if edit.input_index is not None:
                            detail += f" · {CHANNELS[edit.input_index]}"
                        self.set_status(result[status], detail)
                        self.render_channels()
                        self.editor.render()
                        self.update_controls()
                    elif kind == "test_tone_state":
                        status, actual = data
                        self.change_pending = False
                        self.test_tone.show_state(actual)
                        self.set_status(status)
                        self.update_controls()
                    elif kind == "gates_loaded":
                        self.change_pending = False
                        self.gates.show_rows(data)
                        self.set_status("gate_loaded")
                        self.update_controls()
                    elif kind == "gate_changed":
                        index, status, actual, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.gates.show_readback(index, actual)
                        result = {"verified": "change_confirmed", "mismatch": "change_mismatch", "stale": "gate_stale",
                                  "linked": "dynamics_linked"}
                        self.set_status(result[status], CHANNELS[index])
                        self.render_channels()
                        self.editor.render()
                        self.update_controls()
                    elif kind == "compressors_loaded":
                        self.change_pending = False
                        self.compressors.show_rows(data)
                        self.set_status("compressor_loaded")
                        self.update_controls()
                    elif kind == "compressor_changed":
                        index, status, actual, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.compressors.show_readback(index, actual)
                        result = {"verified": "change_confirmed", "mismatch": "change_mismatch", "stale": "compressor_stale",
                                  "linked": "dynamics_linked"}
                        self.set_status(result[status], CHANNELS[index])
                        self.render_channels()
                        self.editor.render()
                        self.update_controls()
                    elif kind == "fir_coefficients":
                        index, coefficients = data
                        self.fir_export.finish(index, coefficients)
                        self.change_pending = False
                        self.update_controls()
                    elif kind == "fir_export_error":
                        code, index = data
                        self.change_pending = False
                        self.set_status(code, CHANNELS[index])
                        self.update_controls()
                    elif kind == "fir_generator_loaded":
                        self.change_pending = False
                        self.fir_generator.show_rows(data)
                        self.set_status("fir_generator_loaded")
                        self.update_controls()
                    elif kind == "fir_generator_changed":
                        index, status, actual, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.fir_generator.show_readback(index, actual)
                        result = {"verified": "change_confirmed", "mismatch": "change_mismatch", "stale": "fir_generator_stale"}
                        self.set_status(result[status], CHANNELS[index])
                        self.render_channels()
                        self.editor.render()
                        self.update_controls()
                    elif kind == "limiters_loaded":
                        self.change_pending = False
                        self.limiters.show_rows(data)
                        self.set_status("limiter_loaded")
                        self.update_controls()
                    elif kind == "limiter_changed":
                        index, status, actual, self.settings, self.crossovers = data
                        self.change_pending = False
                        self.limiters.show_readback(index, actual)
                        result = {"verified": "change_confirmed", "mismatch": "change_mismatch", "stale": "limiter_stale",
                                  "linked": "dynamics_linked"}
                        self.set_status(result[status], CHANNELS[index])
                        self.render_channels()
                        self.editor.render()
                        self.update_controls()
                    elif kind == "preset_directory":
                        self.change_pending = False
                        self.presets.show_directory(data)
                        self.set_status("preset_loaded")
                        self.update_controls()
                    elif kind == "preset_recalled":
                        result, slot, active, records, fir_modes, settings, crossovers = data
                        self.change_pending = False
                        if result == "verified":
                            self.apply_recalled_configuration(active, records, fir_modes, settings, crossovers)
                            self.presets.show_current(slot, active)
                            self.set_status("preset_verified", slot.label)
                        else:
                            self.presets.show_current(slot, None)
                            self.set_status("preset_stale", slot.label)
                        self.update_controls()
                    elif kind == "preset_stored":
                        result, slot, active = data
                        self.change_pending = False
                        if result == "verified":
                            self.active_preset = active
                            self.meters = ()
                            self.meters_delayed = True
                            self.render_active_preset()
                            self.render_channels()
                            self.presets.show_current(slot, active)
                            self.set_status("preset_stored", slot.label)
                        else:
                            self.presets.show_current(slot, None)
                            self.set_status("store_stale", slot.label)
                        self.update_controls()
                    elif kind == "meters_delayed":
                        self.meters_delayed = True
                        self.meters = ()
                        self.render_channels()
                        self.update_controls()
                    elif kind == "meters":
                        self.meters, self.mini_input_flags = data
                        self.render_channels()
                        if self.meters_delayed:
                            self.meters_delayed = False
                            self.update_controls()
                    elif kind == "error":
                        self.set_status(*data)
        except Empty:
            self.poll_after = self.root.after(33, self.poll_events)

    def apply_recalled_configuration(self, active, records, fir_modes, settings, crossovers):
        self.active_preset, self.settings, self.crossovers = active, settings, crossovers
        self.fir_modes = fir_modes
        self.meters = ()
        self.meters_delayed = True
        self.render_active_preset()
        self.set_channel_labels(records)
        for index in range(len(self.rows)):
            self.reset_gain_input(index)
        self.editor.hide()
        self.equalizer.hide()
        self.routing.hide()
        self.gates.hide()
        self.compressors.hide()
        self.limiters.hide()
        self.fir_generator.hide()
        self.fir_export.hide()
        self.render_channels()

    def format_active_preset(self, preset: ActivePreset | None) -> str:
        if preset is None:
            return ""
        parts = [self.tr("active_preset")]
        if preset.slot is not None:
            parts.append("F00" if preset.slot == 0 else f"U{preset.slot:02d}")
        if preset.name:
            parts.append(preset.name)
        return " · ".join(parts)

    def render_active_preset(self) -> None:
        text = self.format_active_preset(self.active_preset)
        self.preset_text.set(text)
        if text:
            self.preset_label.grid()
        else:
            self.preset_label.grid_remove()

    def set_channel_labels(self, records: tuple[bytes | None, ...] = ()) -> None:
        self.channel_name_records = records
        for index, (row, channel) in enumerate(zip(self.rows, CHANNELS)):
            raw = records[index] if records else None
            name = None if raw is None else decode_label(raw)
            row.label.set(f"{channel} · {name}" if name and name != channel else channel)

    def refresh_channel_selectors(self):
        self.fir_export.refresh_labels()
        labels = tuple(row.label.get() for row in self.rows)
        self.equalizer.refresh_channel_labels()
        selection = self.editor.channel.current()
        self.editor.channel.configure(values=labels)
        if selection >= 0:
            self.editor.channel.current(selection)
        for editor, index in (
            (self.routing, self.routing.output), (self.gates, self.gates.input),
            (self.compressors, self.compressors.selected), (self.limiters, self.limiters.output),
            (self.fir_generator, self.fir_generator.selected),
        ):
            editor.render_rows()
            if index is not None:
                editor.selected_label.set(labels[index])

    def reset_gain_input(self, index):
        value = self.settings[index].gain_db
        self.rows[index].gain_input.set(self.format_number(value, 1) if value is not None else "")

    def format_number(self, value, digits):
        number = f"{value:.{digits}f}"
        return number.replace(".", ",") if self.language else number

    def format_db(self, value, digits):
        return "—" if value is None else self.format_number(value, digits) + " dB"

    def format_delay(self, value: float | None) -> str:
        return "—" if value is None else self.format_delay_number(value) + " ms"

    def format_delay_number(self, value: float) -> str:
        # Match the displayed decimal midpoint rounding of the Electron app.
        rounded = floor(value * 1000 + 0.5) / 1000
        return self.format_number(rounded, 3)

    @staticmethod
    def _show_cell(widget, visible):
        if visible and not widget.winfo_manager():
            widget.grid()
        elif not visible and widget.winfo_manager():
            widget.grid_remove()

    def render_channels(self):
        firmware = self.firmware.get()
        mini = firmware in MINI_FIRMWARE
        classic = uses_classic_meters(firmware)
        slots = meter_channel_indices(firmware)
        meters = dict(zip(slots, self.meters))
        meters_only = len(slots) != len(self.rows)
        unknown_meter = Meter(None)
        if mini and self.mini_input_flags is not None:
            labels = []
            for key, value in zip(("mini_signal", "mini_clip"), self.mini_input_flags):
                state = "unknown" if value is None else "on" if value else "off"
                labels.append(f"{self.tr(key)} {self.tr('mini_indicator_' + state)}")
            self.mini_status.configure(text=" · ".join(labels))
            self.mini_status.grid()
        else:
            self.mini_status.grid_remove()
        visible_columns = range(8) if self.compact_scalar_controls() else (0, 4, 5, 6)
        for column, heading in self.channel_headings:
            self._show_cell(heading, not meters_only or column in visible_columns)
        for index, row in enumerate(self.rows):
            visible = index in slots
            for column, widget in row.widgets:
                self._show_cell(widget, visible and (not meters_only or column in visible_columns))
            if not visible:
                continue
            settings = self.settings[index] if self.settings else Settings(None, None)
            meter = meters.get(index, unknown_meter)
            row.gain.set(self.format_db(settings.gain_db, 1))
            row.delay.set(self.format_delay(settings.delay_ms))
            polarity = settings.polarity_inverted
            row.polarity.set("—" if polarity is None else self.tr("polarity_inverted" if polarity else "polarity_normal"))
            row.mute.set("—" if settings.muted is None else self.tr("muted" if settings.muted else "unmuted"))
            row.mute_button.configure(style="Muted.TButton" if settings.muted else "Channel.TButton")
            row.level.set(self.format_db(meter.level_db, 2))
            row.fill.set(0 if meter.level_db is None else max(0, min(60, meter.level_db + 60)))
            flags = []
            if meter.clip:
                flags.append("CLIP")
            elif classic and self.meters and meter.clip is None:
                flags.append("CLIP?")
            activity = meter.panel_limit if classic or mini else meter.limiter
            label = "COMP/LIM" if mini else "LIM"
            if activity:
                flags.append(label)
            elif (classic or mini) and self.meters and index >= FIRST_OUTPUT and activity is None:
                flags.append(label + "?")
            row.flags.set(" ".join(flags))

    def close(self):
        if self.worker is None:
            self.root.after_cancel(self.poll_after)
            self.root.destroy()
        else:
            self.closing = True
            self.toggle_connection()


def main() -> None:
    root = tk.Tk()
    ControllerWindow(root)
    root.mainloop()
