"""Local Mini preset simulation using the working and preset images from both V010 replays."""

import json
from importlib.resources import files
from struct import pack_into, unpack_from

from .mini import MiniPresetSlot, decode_mini_settings
from .presets import PresetDirectory
from .protocol import ActivePreset, MINI_FIRMWARE


def encode_simulation_name(name):
    if not isinstance(name, str) or len(name) > 14 or any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f for c in name):
        return None
    try:
        return name.encode("cp1252").ljust(14, b" ")
    except UnicodeEncodeError:
        return None


def _name(raw):
    return raw.decode("cp1252").rstrip(" ")


class SimulatedPresetSlot(MiniPresetSlot):
    @property
    def name(self):
        return _name(self.raw_name)


class MiniPresetSimulation:
    def __init__(self, firmware):
        if firmware not in MINI_FIRMWARE:
            raise ValueError("Unknown Mini identity")
        self.firmware = firmware
        images = json.loads(files(__package__).joinpath("mini-preset-images.json").read_text("ascii"))
        images = {key: bytes.fromhex("".join(lines)) for key, lines in images.items()}
        self.live = bytearray(images["working"])
        self.records = {0: images["factory"], 1: images["first"], 30: images["last"]}
        self.active = 7

    def settings(self):
        return decode_mini_settings(self.live)

    def _slot(self, slot):
        record = self.records.get(slot)
        name = record[2:16] if record is not None else b"Stale Old U02!" if slot == 2 else b""
        return SimulatedPresetSlot(slot, record is not None, name)

    def directory(self):
        return PresetDirectory(ActivePreset(self.active, _name(self.live[2:16])),
                               tuple(self._slot(slot) for slot in range(31)))

    def set_mute(self, muted):
        mask, = unpack_from("<H", self.live, 410)
        pack_into("<H", self.live, 410, mask | 1 if muted else mask & ~1)

    def recall(self, slot):
        if slot not in self.records:
            raise ValueError("Select a stored preset")
        self.live[:420] = self.records[slot][:420]
        for offset in (420, 422, 428):
            pack_into("<H", self.live, offset, 0)
        self.active = slot

    def store(self, slot, name, overwrite):
        if type(slot) is not int or not 1 <= slot <= 30:
            raise ValueError("Select a user slot")
        encoded = encode_simulation_name(name)
        if encoded is None:
            raise ValueError("Invalid preset name")
        target = self._slot(slot)
        if overwrite != (target if target.occupied else None):
            raise ValueError("Confirm the current preset")
        self.live[2:16] = encoded
        old = self.records.get(slot, bytes(2))
        self.records[slot] = b"\xff" + old[1:2] + self.live[2:421]
        self.active = slot
