import unittest
from struct import pack
from threading import Event, Timer
from unittest.mock import patch

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, reply


class PresetTests(unittest.TestCase):
    def test_catalog_reports_actual_active_and_empty_slots_with_stored_names(self):
        for firmware, count in (("DSP408 V0104", 20), ("FIR408 V0113P", 19)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.preset_flags[0] = 0xFF
                peer.dsp.preset_flags[-1] = 0xFF
                peer.dsp.preset_names = {0: b"First\x1f", count - 1: b"Last saved"}
                peer.dsp.active_slot = count
                peer.dsp.config_overrides[2] = b"Last saved    "
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    start = len(peer.dsp.requests)
                    catalog = session.read_presets()
                    self.assertEqual((catalog.active.slot, catalog.active.name), (count, "Last saved"))
                    self.assertEqual([(slot.number, slot.name, slot.occupied)
                                      for slot in (catalog.slots[0], catalog.slots[1], catalog.slots[2], catalog.slots[-1])],
                                     [(0, "Default Preset", True), (1, "First?", True), (2, None, False),
                                      (count, "Last saved", True)])
                    self.assertEqual(peer.dsp.requests[start:], [
                        (0x14, ()), (0x27, (0,)), (0x22, ()), *((0x29, (i,)) for i in range(count)),
                        (0x27, (0,)), (0x14, ()),
                    ])

    def test_external_recall_or_rename_during_directory_read_requires_a_fresh_snapshot(self):
        from tests.test_mini_settings import mini_usb

        for firmware in ("DSP408 V0104", "4x4MINI V010"):
            for switch_slot in (True, False):
                with self.subTest(firmware=firmware, switch_slot=switch_slot):
                    if firmware.startswith("4x4"):
                        link = mini_usb(firmware)
                        dsp = link.dsp
                        session = DspSession(link)
                        read = session.read_mini_presets
                    else:
                        peer = self.enterContext(LoopbackDsp(firmware))
                        link = self.enterContext(TcpLink.open(*peer.server_address))
                        dsp = peer.dsp
                        session = DspSession(link)
                        read = session.read_presets
                    respond = dsp.respond
                    def external_change(request):
                        result = respond(request)
                        if request[3:] == b"\x29\x04":
                            dsp.config_overrides[2] = b"Another".ljust(14, b" ")
                            if switch_slot:
                                dsp.active_slot = 2
                        return result
                    with patch.object(dsp, "respond", side_effect=external_change), self.assertRaisesRegex(DspError, "preset_changed"):
                        read()
                    self.assertEqual(read().active.name, "Another")
                    self.assertFalse(dsp.received_write)

    def test_verified_recall_replaces_all_channel_state_after_ack_and_raw_name_match(self):
        for firmware, count, slot, gain_address in (
            ("DSP408 V0104", 29, 20, 148),
            ("FIR408 V0113P", 32, 19, 146),
        ):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.preset_flags[slot - 1] = 0xFF
                peer.dsp.preset_names[slot - 1] = b"Stage"
                peer.dsp.preset_configurations[slot] = {
                    2: b"Stage\x00".ljust(14, b"\x00"), 16: b"Lead    ", gain_address: pack("<H", 250),
                }
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    before = session.read_presets().slots[slot]
                    start = len(peer.dsp.requests)
                    status, actual = session.recall_preset(before)
                    self.assertEqual((status, actual), ("verified", before))
                    self.assertEqual(peer.dsp.requests[start:], [
                        (0x22, ()), (0x29, (slot - 1,)), (0x20, (slot,)), (0x14, ()),
                        *((0x27, (block,)) for block in range(count)),
                        (0x27, (0,)), (0x14, ()),
                    ])
                    self.assertEqual((session.active_preset.slot, session.active_preset.name), (slot, "Stage"))
                    self.assertEqual(session.settings[0].gain_db, -3)
                    self.assertEqual(session.channel_names[0], "Lead")

    def test_changed_name_or_occupancy_stops_before_sending_recall(self):
        for changed in ("name", "occupied"):
            with (self.subTest(changed=changed), LoopbackDsp("FIR408 V0113P") as peer,
                  TcpLink.open(*peer.server_address) as link):
                session = DspSession(link)
                peer.dsp.preset_flags[0] = 0xFF
                peer.dsp.preset_names[0] = b"Before"
                before = session.read_presets().slots[1]
                if changed == "name":
                    peer.dsp.preset_names[0] = b"After"
                else:
                    peer.dsp.preset_flags[0] = 0
                status, current = session.recall_preset(before)
                self.assertEqual(status, "stale")
                self.assertNotEqual(current, before)
                self.assertFalse(any(command == 0x20 for command, _ in peer.dsp.requests))
                self.assertEqual(len(session.read_meters()), 12)

    def test_partial_directory_request_requires_reconnect_before_any_write(self):
        for operation in ("read", "recall"):
            with (self.subTest(operation=operation), LoopbackDsp("FIR408 V0113P") as peer,
                  TcpLink.open(*peer.server_address) as link):
                peer.dsp.preset_flags[0] = 0xFF
                peer.dsp.preset_names[0] = b"Stage"
                session = DspSession(link)
                baseline = session.read_presets().slots[1]

                def partial_send(payload, _deadline):
                    self.assertEqual(payload[3], 0x14 if operation == "read" else 0x22)
                    link.socket.sendall(encode_frame(payload)[:4])
                    raise TimeoutError

                with patch.object(link, "send", side_effect=partial_send):
                    if operation == "read":
                        with self.assertRaisesRegex(DspError, "send_timeout"):
                            session.read_presets()
                    else:
                        with self.assertRaisesRegex(DspError, "reconnect_required"):
                            session.recall_preset(baseline)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_gain(11, -8)
                self.assertFalse(any(command in (0x20, 0x34) for command, _ in peer.dsp.requests))

    def test_uncertain_recall_disallows_future_operations_and_never_retries(self):
        for fault in ("no-ack", "no-readback", "wrong-slot", "wrong-name", "invalid-settings"):
            with (self.subTest(fault=fault), LoopbackDsp("FIR408 V0113P", write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.PRESET_ACK_TIMEOUT", 0.12)):
                session = DspSession(link)
                before = session.read_presets().slots[0]
                peer.dsp.failed_readback_blocks = (31,)
                if fault == "wrong-slot":
                    # Only the post-recall selector is queried after opening the directory.
                    peer.reply_overrides[(0x14, ())] = encode_frame(reply(0x14, b"\x01"))
                if fault == "wrong-name":
                    peer.dsp.preset_configurations[0] = {2: b"Other preset  "}
                if fault == "invalid-settings":
                    peer.dsp.preset_configurations[0] = {146: b"\xff\xff"}
                with self.assertRaisesRegex(DspError, "preset_unverified"):
                    session.recall_preset(before)
                self.assertEqual(peer.dsp.requests.count((0x20, (0,))), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_gain(11, -5)

    def test_slot_switch_during_full_read_never_confirms_the_old_slot(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            before = session.read_presets().slots[0]
            send = link.send

            def switch_during_dump(payload, deadline):
                if payload[3:] == b"\x27\x11":
                    peer.dsp.active_slot = 1
                return send(payload, deadline)

            with patch.object(link, "send", side_effect=switch_during_dump):
                with self.assertRaisesRegex(DspError, "preset_unverified"):
                    session.recall_preset(before)
            self.assertEqual(peer.dsp.requests.count((0x20, (0,))), 1)
            with self.assertRaisesRegex(DspError, "reconnect_required"):
                session.read_presets()

    def test_recall_waits_for_slow_ack_and_gates_edits_until_new_meter_sample(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            factory = session.read_presets().slots[0]
            gate = Event()
            peer.reply_gates[(0x20, (0,))] = gate
            timer = Timer(0.18, gate.set)
            timer.start()
            try:
                with patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1):
                    self.assertEqual(session.recall_preset(factory)[0], "verified")
                with self.assertRaisesRegex(DspError, "preset_waiting_for_meter"):
                    session.set_gain(11, -6)
                self.assertEqual(len(session.read_meters()), 12)
                self.assertTrue(session.set_gain(11, -6))
            finally:
                gate.set()
                timer.join()

    def test_usb_and_unoccupied_slots_do_not_send_recall(self):
        usb = SimulatedUsb("FIR408 V0113P")
        session = DspSession(usb)
        usb.dsp.requests.clear()
        with self.assertRaisesRegex(DspError, "read_only"):
            session.read_presets()
        with self.assertRaisesRegex(DspError, "read_only"):
            session.recall_preset(None)
        self.assertFalse(usb.dsp.requests)
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            empty = session.read_presets().slots[20]
            with self.assertRaisesRegex(DspError, "preset_empty"):
                session.recall_preset(empty)
            self.assertFalse(any(command == 0x20 for command, _ in peer.dsp.requests))
