"""Preset selectors, directory rows, and names from the DSP."""

from dataclasses import dataclass

from .protocol import (
    CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE, COMPACT_METER_LAYOUTS, FIR_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE,
    MINI_FIRMWARE, PRESET_NAME_SIZE, ActivePreset, DspError, decode_label,
)

FIR_PRESET_FIRMWARE = (FIR_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE)
USB_PRESET_FIRMWARE = (
    *MINI_FIRMWARE, CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE, *COMPACT_METER_LAYOUTS, *FIR_PRESET_FIRMWARE,
)


@dataclass(frozen=True)
class PresetSlot:
    number: int
    occupied: bool
    raw_name: bytes

    @property
    def name(self) -> str | None:
        return decode_label(self.raw_name) if self.occupied else None

    @property
    def label(self) -> str:
        return "F00" if self.number == 0 else f"U{self.number:02d}"


FACTORY_PRESET = PresetSlot(0, True, b"Default Preset")


@dataclass(frozen=True)
class PresetDirectory:
    active: ActivePreset
    slots: tuple[PresetSlot, ...]


def slot_count(firmware: str) -> int:
    if firmware in MINI_FIRMWARE:
        return 30
    return 19 if firmware in FIR_PRESET_FIRMWARE else 20


def encode_preset_name(name: str) -> bytes:
    if (not isinstance(name, str) or not name.rstrip(" ") or len(name) > PRESET_NAME_SIZE
            or any(not 0x20 <= ord(char) <= 0x7E for char in name)):
        raise DspError("invalid_store_name")
    return name.encode("ascii").ljust(PRESET_NAME_SIZE, b" ")
