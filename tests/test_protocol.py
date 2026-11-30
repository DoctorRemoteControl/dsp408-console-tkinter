import struct
import unittest
from math import nextafter

from dsp408_controller.protocol import (
    DspError,
    FrameDecoder,
    decode_active_preset_name,
    decode_channel_names,
    decode_meters,
    decode_settings,
    delay_word,
    encode_frame,
    gain_from_word,
    gain_word,
    identify,
    required_blocks,
)


class ProtocolTests(unittest.TestCase):
    def test_delay_preserves_readback_and_truncates_the_immediately_lower_float(self):
        self.assertEqual(delay_word(0), 0)
        for raw in range(1, 65281):
            readback = raw / 96
            self.assertEqual(delay_word(readback), raw)
            self.assertEqual(delay_word(nextafter(readback, 0)), raw - 1)

    def test_frame_reassembles_split_header_and_rejects_bad_checksum(self):
        meter = bytes.fromhex("100201000140100341")
        self.assertEqual(encode_frame(b"\x01\x00\x01\x40"), meter)
        bad = meter[:-1] + bytes([meter[-1] ^ 1])
        decoder = FrameDecoder()
        self.assertEqual(decoder.feed(b"noise\x10"), [])
        self.assertEqual(decoder.feed(meter[1:6]), [])
        self.assertEqual(decoder.feed(meter[6:] + bad + meter), [b"\x01\x00\x01\x40"] * 2)

    def test_firmware_identity_trims_padding_and_rejects_other_profiles(self):
        self.assertEqual(identify(b" DSP408 V0104 \x00"), "DSP408 V0104")
        self.assertEqual(identify(b"FIR408 V0113P"), "FIR408 V0113P")
        with self.assertRaises(DspError):
            identify(b"FIR408 V0113")

    def test_channel_gain_selects_nearest_with_ties_toward_higher_gain(self):
        for entered, raw in ((-20.9, 78), (-20.25, 80), (-19.85, 82), (-15.95, 121),
                             (-15.950000000000001, 120), (0.05, 281), (11.95, 400)):
            with self.subTest(entered=entered):
                self.assertEqual(gain_word(entered), raw)
        for raw in range(401):
            self.assertEqual(gain_word(gain_from_word(raw)), raw)

    def test_configuration_uses_the_firmware_specific_gain_and_mute_offsets(self):
        for firmware, gain_offset, mute_offset in (
            ("DSP408 V0104", 0, 10),
            ("FIR408 V0113P", 24, 34),
        ):
            with self.subTest(firmware=firmware):
                blocks = {index: bytearray(50) for index in required_blocks(firmware)}
                blocks[0x1C][gain_offset:gain_offset + 2] = (220).to_bytes(2, "little")
                blocks[0x1C][mute_offset] = 0x80
                settings = decode_settings(firmware, blocks)
                self.assertEqual(len(settings), 12)
                self.assertEqual(settings[11].gain_db, -6.0)
                self.assertTrue(settings[11].muted)
                self.assertFalse(settings[10].muted)
                self.assertEqual(settings[10].gain_db, -60.0)

    def test_meter_scales_use_different_wire_encodings(self):
        dsp = bytearray(42)
        dsp[:4] = bytes([1, 0, 39, 0x40])
        dsp[4:7] = b"\x00\x3f\x00"  # Float32 amplitude 0.5.
        dsp[7:10] = b"\x80\x7f\x00"  # Float32 infinity is unavailable.
        dsp[41] = 0x80
        dsp_meters = decode_meters("DSP408 V0104", dsp)
        self.assertAlmostEqual(dsp_meters[0].level_db, -6.0206, places=4)
        self.assertIsNone(dsp_meters[1].level_db)
        self.assertFalse(dsp_meters[0].clip)
        self.assertTrue(dsp_meters[11].limiter)

        fir = bytearray(46)
        fir[:4] = bytes([1, 0, 43, 0x40])
        struct.pack_into("<HB", fir, 4, 0x3F30, 128)
        fir[7:10] = b"\x00\xff\x00"
        fir_meters = decode_meters("FIR408 V0113P", fir)
        self.assertAlmostEqual(fir_meters[0].level_db, 36.77, places=2)
        self.assertFalse(fir_meters[0].clip)
        self.assertEqual(fir_meters[1].level_db, -60)
        self.assertFalse(fir_meters[1].clip)
        self.assertFalse(fir_meters[2].clip)

    def test_fir_editor_scale_keeps_the_original_relative_scale(self):
        payload = bytearray.fromhex("01 00 2B 40 00 3F 00 ED FF 21 80 7F 00") + bytes(33)
        for firmware in ("FIR408 V0113P", "FIR408 V0115P"):
            half, silence, invalid = decode_meters(firmware, payload)[:3]
            self.assertAlmostEqual(half.editor_level_db, -6.020599913, places=7)
            self.assertEqual(silence.editor_level_db, -140)
            self.assertIsNone(invalid.editor_level_db)
            self.assertAlmostEqual(half.level_db, 34.48 if firmware.endswith("113P") else -6.02, places=2)

    def test_fir_panel_limit_respects_the_synchronized_ratio_and_threshold(self):
        payload = bytearray.fromhex("01 00 2B 40") + bytes(42)
        payload[41] = 0xff
        config = bytearray(1556)
        for i, (ratio, threshold) in enumerate(((0, 80), (15, 220), (15, 80))):
            start = 658 + 108 * i
            struct.pack_into("<H", config, start, ratio)
            struct.pack_into("<H", config, start + 8, threshold)
        blocks = {i: config[i * 50:(i + 1) * 50] for i in range(32)}
        outputs = decode_meters("FIR408 V0113P", payload, blocks)[4:7]
        self.assertEqual([m.limiter for m in outputs], [True, True, True])
        self.assertEqual([m.panel_limit for m in outputs], [False, False, True])
        self.assertIsNone(decode_meters("FIR408 V0113P", payload)[4].panel_limit)

    def test_fir_meter_clip_uses_each_firmwares_valid_samples_and_evidence_bounds(self):
        for firmware in ("FIR408 V0113P", "FIR408 V0115P"):
            measured = firmware == "FIR408 V0113P"
            bounds = (
                [(0x3F34F1, 0x3F35A0), (0x3F34F1, 0x3F3643)] + [(0x3F3431, 0x3F35A0)] * 2
                + [(0x3FAFE8, 0x3FBB94)] * 6 + [(0x3FB04E, 0x3FBC67), (0x3FB054, 0x3FBC92)]
            ) if measured else [(0x3F353A, 0x3F353C)] * 4 + [(0x3FB4CD, 0x3FB4CF)] * 8
            payload = bytearray.fromhex("01 00 2B 40") + bytes(42)
            for channel, (off, on) in enumerate(bounds):
                with self.subTest(firmware=firmware, channel=channel):
                    offset = 4 + channel * 3
                    for packed, expected in ((off, False), (off + 1, None), (on - 1, None), (on, True)):
                        struct.pack_into("<HB", payload, offset, packed >> 8, packed & 255)
                        self.assertEqual(decode_meters(firmware, payload)[channel].clip, expected)
                    for invalid in ("00 80 00", "80 BF 00", "80 7F 00", "C0 7F 00"):
                        payload[offset:offset + 3] = bytes.fromhex(invalid)
                        sample = decode_meters(firmware, payload)[channel]
                        self.assertEqual((sample.level_db, sample.clip), (None, None))
                    payload[offset:offset + 3] = bytes.fromhex("ED FF 21")
                    sample = decode_meters(firmware, payload)[channel]
                    self.assertEqual((sample.level_db, sample.clip), (-60 if measured else -140, False))

    def test_v0104_clip_uses_packed_float_boundaries_for_inputs_and_outputs(self):
        payload = bytearray.fromhex(
            "01 00 27 40 35 3F 3A 35 3F 3B 35 3F 3C 80 7F 00 "
            "B4 3F CD B4 3F CE B4 3F CF 80 BF 00"
        ) + bytes(14)
        meters = decode_meters("DSP408 V0104", payload)
        self.assertEqual([meter.clip for meter in meters[:8]],
                         [False, None, True, None, False, None, True, None])
        self.assertAlmostEqual(meters[1].level_db, -3, places=3)
        self.assertAlmostEqual(meters[5].level_db, 3, places=3)

    def test_v0104_panel_limit_uses_each_raw_flag_and_its_stored_word(self):
        payload = bytearray.fromhex("01 00 27 40") + bytes(36) + bytearray((0x27, 0xEE))
        config = bytearray(1450)
        for address, word in ((654, 0x100), (758, 0), (774, 220), (862, 0),
                              (878, 0), (982, 219), (1190, 220), (1294, 220)):
            struct.pack_into("<H", config, address, word)
        blocks = {index: bytes(config[index * 50:(index + 1) * 50]) for index in range(29)}
        del blocks[27]
        meters = decode_meters("DSP408 V0104", payload, blocks)
        self.assertEqual([meter.compressor for meter in meters[4:]], [True, True, True, False, False, True, False, False])
        self.assertEqual([meter.limiter for meter in meters[4:]], [False, True, True, True, False, True, True, True])
        self.assertEqual([meter.panel_limit for meter in meters[4:]], [True, False, True, True, False, False, False, None])
        self.assertIsNone(meters[0].panel_limit)
        self.assertIsNone(meters[0].compressor)

    def test_malformed_meter_response_fails_validation(self):
        with self.assertRaises(DspError):
            decode_meters("FIR408 V0113P", bytes.fromhex("01000140"))

    def test_names_use_known_addresses_and_can_span_configuration_blocks(self):
        v0104 = {
            0: bytes(16) + b"A\x00\x80 B \x7f " + bytes(26),
            5: bytes(46) + b"CENT",
            6: b"ER\x00 " + bytes(46),
            26: bytes(4) + b"Sub West" + bytes(38),
        }
        names = decode_channel_names("DSP408 V0104", v0104)
        self.assertEqual(len(names), 12)
        self.assertEqual(names[0], "A?? B ?")
        self.assertIsNone(names[1])
        self.assertEqual(names[2], "CENTER")
        self.assertEqual(names[11], "Sub West")

        fir = {2: bytes(50), 3: bytes(4) + b"Vocals \x00" + bytes(38),
               26: bytes(24) + b"Fill L\x00 " + bytes(18)}
        names = decode_channel_names("FIR408 V0113P", fir)
        self.assertEqual(names[1], "Vocals")
        self.assertEqual(names[11], "Fill L")

    def test_missing_or_short_cross_block_name_does_not_read_filler(self):
        for blocks in (
            {5: bytes(46) + b"CENT"},
            {5: bytes(46) + b"CEN", 6: b"ER\x00 " + bytes(46)},
            {5: bytes(46) + b"CENT", 6: b"ER\x00"},
            {5: bytes(46) + b" \x00  ", 6: b"  \x00 " + bytes(46)},
        ):
            with self.subTest(blocks=blocks):
                self.assertIsNone(decode_channel_names("DSP408 V0104", blocks)[2])

    def test_active_preset_name_reads_exactly_fourteen_bytes_from_block_zero(self):
        record = b"Main\x00\x80\x7f L".ljust(14, b" ")
        blocks = {0: b"\xff\xff" + record + b"Adjacent"}
        self.assertEqual(decode_active_preset_name(blocks), "Main??? L")
        self.assertIsNone(decode_active_preset_name({}))
        self.assertIsNone(decode_active_preset_name({0: b"00" + record[:-1]}))
        self.assertIsNone(decode_active_preset_name({0: b"00" + b" \x00" * 7}))

    def test_timing_words_follow_gain_across_block_boundaries(self):
        v0104 = {
            2: bytes(48) + struct.pack("<H", 220),
            3: struct.pack("<HH", 0x8000, 6) + bytes(46),
            25: bytes(46) + struct.pack("<HH", 280, 1),
            26: struct.pack("<H", 65280) + bytes(48),
        }
        settings = decode_settings("DSP408 V0104", v0104, include_timing=True)
        self.assertEqual(settings[0].gain_db, -6)
        self.assertTrue(settings[0].polarity_inverted)
        self.assertEqual(settings[0].delay_ms, 0.0625)
        self.assertTrue(settings[10].polarity_inverted)
        self.assertEqual(settings[10].delay_ms, 680)
        self.assertIsNone(settings[1].delay_ms)
        self.assertIsNone(settings[1].polarity_inverted)

        fir = {
            2: bytes(46) + struct.pack("<HH", 280, 0),
            3: struct.pack("<H", 96) + bytes(48),
            28: bytes(24) + struct.pack("<HHH", 220, 2, 65281) + bytes(20),
        }
        settings = decode_settings("FIR408 V0113P", fir, include_timing=True)
        self.assertIs(settings[0].polarity_inverted, False)
        self.assertEqual(settings[0].delay_ms, 1)
        self.assertIsNone(settings[11].polarity_inverted)
        self.assertIsNone(settings[11].delay_ms)
        partial = decode_settings("FIR408 V0113P", {2: fir[2]}, include_timing=True)
        self.assertIs(partial[0].polarity_inverted, False)
        self.assertIsNone(partial[0].delay_ms)
