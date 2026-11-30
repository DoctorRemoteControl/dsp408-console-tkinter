import unittest
from threading import Event, Timer
from unittest.mock import patch

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, reply


class StoreTests(unittest.TestCase):
    def test_stores_in_last_user_slot_and_checks_firmware_active_metadata(self):
        for firmware, slot in (("DSP408 V0104", 20), ("FIR408 V0113P", 19)):
            with (self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer,
                  TcpLink.open(*peer.server_address) as link):
                session = DspSession(link)
                target = session.read_presets().slots[slot]
                start = len(peer.dsp.requests)
                status, stored = session.store_preset(target, "  Stage  ", overwrite=False)
                self.assertEqual((status, stored.occupied, stored.name), ("verified", True, "  Stage"))
                entry = [(0x22, ()), (0x29, (slot - 1,))]
                check_name_ack_slot = [(0x14, ())] if firmware == "FIR408 V0113P" else []
                self.assertEqual(peer.dsp.requests[start:], [
                    *entry, (0x26, tuple(b"  Stage       ")), *check_name_ack_slot, *entry, (0x21, (slot,)), (0x12, ()),
                    *entry, (0x27, (0,)), (0x14, ()),
                ])
                self.assertEqual(session.active_preset.slot, slot if slot == 19 else 0)
                self.assertEqual(session.active_preset.name, "  Stage")
                with self.assertRaisesRegex(DspError, "preset_waiting_for_meter"):
                    session.set_gain(11, -6)
                self.assertEqual(len(session.read_meters()), 12)

    def test_contradictory_naming_ack_stops_before_flash_even_if_a_generic_ack_follows(self):
        for checked in (True, False):
            with (self.subTest(checked=checked), LoopbackDsp("FIR408 V0113P") as peer,
                  TcpLink.open(*peer.server_address) as link):
                session = DspSession(link)
                directory = session.read_presets()
                name = b"New".ljust(14, b" ")
                naming = (0x26, tuple(name))
                # The ACK reports the destination as active although the live selector is F00.
                peer.reply_overrides[naming] = encode_frame(reply(1, bytes((1,)) + name)) + encode_frame(reply(1))
                with self.assertRaisesRegex(DspError, "store_unverified"):
                    session.store_preset(directory.slots[1], "New", overwrite=False,
                                         reviewed_active=directory.active if checked else None)
                self.assertEqual(peer.dsp.requests.count(naming), 1)
                self.assertNotIn((0x21, (1,)), peer.dsp.requests)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_presets()

    def test_bare_fir_naming_ack_does_not_need_an_extra_selector_query(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            before = session.read_presets().slots[1]
            naming = (0x26, tuple(b"New".ljust(14, b" ")))
            peer.reply_overrides[naming] = encode_frame(reply(1))
            self.assertEqual(session.store_preset(before, "New", overwrite=False)[0], "verified")
            start = peer.dsp.requests.index(naming)
            stop = peer.dsp.requests.index((0x21, (1,)))
            self.assertEqual(peer.dsp.requests[start + 1:stop], [(0x22, ()), (0x29, (0,))])

    def test_changed_occupancy_even_with_same_raw_name_returns_stale(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            baseline = session.read_presets().slots[1]
            peer.dsp.preset_flags[0] = 0xFF
            status, actual = session.store_preset(baseline, "New", overwrite=False)
            self.assertEqual((status, actual.occupied, actual.raw_name), ("stale", True, baseline.raw_name))
            self.assertFalse(any(command in (0x26, 0x21) for command, _ in peer.dsp.requests))

    def test_existing_slot_requires_overwrite_permission_and_checks_its_exact_name(self):
        with LoopbackDsp("DSP408 V0104") as peer:
            peer.dsp.preset_flags[0] = 0xFF
            peer.dsp.preset_names[0] = b"Other"
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                before = session.read_presets().slots[1]
                with self.assertRaisesRegex(DspError, "confirm_preset_overwrite"):
                    session.store_preset(before, "New", overwrite=False)
                peer.dsp.preset_names[0] = b"OTHER"
                status, current = session.store_preset(before, "New", overwrite=True)
                self.assertEqual((status, current.name), ("stale", "OTHER"))
                self.assertFalse(any(command == 0x26 for command, _ in peer.dsp.requests))
                status, saved = session.store_preset(current, "New", overwrite=True)
                self.assertEqual((status, saved.name), ("verified", "New"))

    def test_flash_ack_can_take_longer_than_ordinary_requests(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            before = session.read_presets().slots[1]
            gate = Event()
            peer.reply_gates[(0x21, (1,))] = gate
            timer = Timer(0.18, gate.set)
            timer.start()
            try:
                with patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1):
                    self.assertEqual(session.store_preset(before, "New", overwrite=False)[0], "verified")
                self.assertEqual(peer.dsp.requests.count((0x21, (1,))), 1)
            finally:
                gate.set()
                timer.join()

    def test_uncertain_store_ends_session_with_no_flash_retries(self):
        for error, sent in (
            ("bad-name-ack", 0), ("changed-after-name", 0), ("no-flash-ack", 1),
            ("no-store-completion", 1), ("wrong-stored-name", 1), ("missing-flag", 1), ("wrong-store-slot", 1),
        ):
            with (self.subTest(error=error), LoopbackDsp("FIR408 V0113P", write_result=error) as peer,
                  TcpLink.open(*peer.server_address) as link,
                  patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1),
                  patch("dsp408_controller.session.PRESET_ACK_TIMEOUT", 0.1)):
                session = DspSession(link)
                target = session.read_presets().slots[1]
                if error == "no-store-completion":
                    peer.extra_replies[(0x21, (1,))] = encode_frame(reply(1))
                with self.assertRaisesRegex(DspError, "store_unverified"):
                    session.store_preset(target, "New", overwrite=False)
                self.assertEqual(peer.dsp.requests.count((0x21, (1,))), sent)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_presets()

    def test_factory_usb_and_invalid_names_are_rejected_before_sending(self):
        usb = SimulatedUsb("FIR408 V0113P")
        session = DspSession(usb)
        with self.assertRaisesRegex(DspError, "invalid_preset_slot"):
            session.store_preset(session.read_presets().slots[0], "New", overwrite=False)
        self.assertFalse(any(command in (0x26, 0x21) for command, _ in usb.dsp.requests))
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            directory = session.read_presets()
            with self.assertRaisesRegex(DspError, "invalid_preset_slot"):
                session.store_preset(directory.slots[0], "New", overwrite=False)
            for name in ("", "   ", "a" * 15, "ä", "new\n"):
                with self.subTest(name=name), self.assertRaisesRegex(DspError, "invalid_store_name"):
                    session.store_preset(directory.slots[1], name, overwrite=False)
            self.assertFalse(any(command in (0x26, 0x21) for command, _ in peer.dsp.requests))
