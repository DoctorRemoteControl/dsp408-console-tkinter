"""DSP global source and stored sine frequency."""

from dataclasses import dataclass

from .protocol import CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE, COMPACT_METER_LAYOUTS

ANALOG_SOURCE = 0
SINE_SOURCE = 3
CLASSIC_TEST_TONE_OFFSET = 36
SINE_FREQUENCIES_HZ = (
    20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630,
    800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000, 20000,
)


def supports_test_tone_write(firmware: str, *, usb: bool) -> bool:
    return not usb and (firmware == CLASSIC_FIRMWARE or firmware in COMPACT_METER_LAYOUTS)


def supports_test_tone_read(firmware: str, *, usb: bool) -> bool:
    return (firmware in (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE)
            or supports_test_tone_write(firmware, usb=usb))


@dataclass(frozen=True)
class TestToneState:
    source_raw: int
    sine_selector: int

    @property
    def frequency_hz(self) -> int | float | None:
        if 0 <= self.sine_selector < len(SINE_FREQUENCIES_HZ):
            return SINE_FREQUENCIES_HZ[self.sine_selector]
        return None
