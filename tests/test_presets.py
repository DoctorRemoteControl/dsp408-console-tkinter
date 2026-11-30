import unittest
from struct import pack
from threading import Event, Timer
from unittest.mock import patch

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, MINI_FIRMWARE, encode_frame
from dsp408_controller.session import DspSession
from tests.test_link_group_edits import emulated_hid
from tests.test_session import LoopbackDsp, SimulatedDsp, SimulatedUsb, reply


class PresetTests(unittest.TestCase):
    def test_fir_usb_stores_and_recalls_the_last_slot(self):
        for firmware, bare in (("FIR408 V0113P", False), ("FIR408 V0113P", True), ("FIR408 V0115P", False)):
            dsp = SimulatedDsp(firmware, write_result="bare-name-ack" if bare else "normal")
            dsp.native_preset_usb = True
            dsp.config_overrides[146] = pack("<H", 221)
            dsp.preset_configurations[0] = {146: pack("<H", 280)}
            with self.subTest(firmware=firmware, bare=bare), emulated_hid(dsp) as link:
                session = DspSession(link)
                directory = session.read_presets()
                status, stored = session.store_preset(directory.slots[19], "Stage", overwrite=False,
                                                     reviewed_active=directory.active)
                self.assertEqual((status, stored.label, stored.name), ("verified", "U19", "Stage"))
                session.read_meters()
                self.assertEqual(session.recall_preset(directory.slots[0])[0], "verified")
                self.assertEqual(dsp.config_overrides[146], pack("<H", 280))
                session.read_meters()
                start = len(dsp.requests)
                self.assertEqual(session.recall_preset(stored)[0], "verified")
                self.assertEqual(dsp.config_overrides[146], pack("<H", 221))
                self.assertIn((0x27, (31,)), dsp.requests[start:])

    def test_fir_usb_bare_name_ack_requires_live_name_before_flash(self):
        dsp = SimulatedDsp("FIR408 V0113P", write_result="bare-name-ack")
        dsp.config_overrides[2] = b"Running       "
        respond = dsp.respond

        def no_rename(request):
            response = respond(request)
            if request[3] == 0x26:
                dsp.config_overrides[2] = b"Running       "
            return response

        with patch.object(dsp, "respond", side_effect=no_rename), emulated_hid(dsp) as link:
            session = DspSession(link)
            directory = session.read_presets()
            with self.assertRaisesRegex(DspError, "store_unverified"):
                session.store_preset(directory.slots[1], "Stage", overwrite=False, reviewed_active=directory.active)
            self.assertIn((0x26, tuple(b"Stage         ")), dsp.requests)
            self.assertNotIn((0x21, (1,)), dsp.requests)

    def test_classic_usb_stores_and_recalls_last_user_slot_with_model_block_geometry(self):
        for model, blocks in (("DSP204", 15), ("DSP206", 19), ("DSP408", 29)):
            for revision in ("V0104", "V0104P"):
                dsp = SimulatedDsp(f"{model} {revision}")
                dsp.native_preset_usb = True
                dsp.config_overrides.update({2: b"Live          ", 148: pack("<H", 221)})
                dsp.preset_configurations[0] = {148: pack("<H", 280)}
                with self.subTest(model=model, revision=revision), emulated_hid(dsp) as link:
                    session = DspSession(link)
                    directory = session.read_presets()
                    self.assertEqual(len(directory.slots), 21)
                    self.assertEqual(directory.slots[-1].label, "U20")
                    status, slot = session.store_preset(directory.slots[-1], "Stage", overwrite=False,
                                                       reviewed_active=directory.active)
                    self.assertEqual((status, slot.name, session.active_preset.slot), ("verified", "Stage", 20))
                    self.assertIn((0x21, (20,)), dsp.requests)
                    session.read_meters()

                    self.assertEqual(session.recall_preset(directory.slots[0])[0], "verified")
                    self.assertEqual(dsp.config_overrides[148], pack("<H", 280))
                    session.read_meters()
                    start = len(dsp.requests)
                    self.assertEqual(session.recall_preset(slot)[0], "verified")
                    self.assertEqual(dsp.config_overrides[148], pack("<H", 221))
                    self.assertEqual((session.active_preset.slot, session.active_preset.name), (20, "Stage"))
                    block_reads = [args for cmd, args in dsp.requests[start:] if cmd == 0x27]
                    self.assertEqual(block_reads, [*((n,) for n in range(blocks)), (0,)])

    def test_mini_usb_stores_then_recalls_an_independent_slot_image(self):
        from tests.test_mini_settings import mini_usb

        for firmware in MINI_FIRMWARE:
            dsp = mini_usb(firmware).dsp
            with self.subTest(firmware=firmware), emulated_hid(dsp) as link:
                session = DspSession(link)
                directory = session.read_presets()
                start = len(dsp.requests)
                outcome, stored = session.store_preset(directory.slots[1], "Stage", overwrite=False,
                                                       reviewed_active=directory.active)
                self.assertEqual((outcome, stored.label, stored.name), ("verified", "U01", "Stage"))
                self.assertEqual((session.active_preset.slot, session.active_preset.name), (1, "Stage"))
                self.assertEqual([request for request in dsp.requests[start:] if request[0] in (0x12, 0x21, 0x26)],
                                 [(0x26, tuple(b"Stage         ")), (0x21, (1,)), (0x12, ())])
                with self.assertRaisesRegex(DspError, "preset_waiting_for_meter"):
                    session.recall_preset(stored)
                session.read_meters()

                dsp.config_overrides[34] = pack("<H", 280)
                self.assertEqual(session.read_mini_settings().channels[0].gain_db, 0)
                before = session.read_presets()
                start = len(dsp.requests)
                self.assertEqual(session.recall_preset(before.slots[1]), ("verified", stored))
                self.assertEqual(dsp.requests[start:], [
                    (0x22, ()), (0x29, (0,)), (0x20, (1,)), (0x14, ()),
                    *((0x27, (block,)) for block in range(10)), (0x12, ()), (0x27, (0,)), (0x14, ()),
                ])
                state = session.read_mini_settings()
                self.assertEqual(state.channels[0].gain_db, -20)
                self.assertEqual(state.tone.source_raw, 0)
                self.assertEqual(state.tone.sine_selector, 0)

    def test_mini_usb_requires_a_correlated_name_reply_before_flash(self):
        from tests.test_mini_settings import mini_usb

        for fault in ("bare-name-ack", "bad-name-ack", "changed-after-name"):
            dsp = mini_usb(MINI_FIRMWARE[0]).dsp
            dsp.write_result = fault
            with self.subTest(fault=fault), emulated_hid(dsp) as link:
                session = DspSession(link)
                directory = session.read_presets()
                with self.assertRaisesRegex(DspError, "store_unverified"):
                    session.store_preset(directory.slots[1], "New", overwrite=False, reviewed_active=directory.active)
                self.assertIn((0x26, tuple(b"New           ")), dsp.requests)
                self.assertFalse(any(command in (0x21, 0x12) for command, _ in dsp.requests))
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_presets()

    def test_mini_usb_uncertain_flash_is_not_retried(self):
        from tests.test_mini_settings import mini_usb

        for fault in ("no-flash-ack", "no-store-completion", "wrong-store-slot", "wrong-stored-name", "missing-flag"):
            dsp = mini_usb(MINI_FIRMWARE[1]).dsp
            dsp.write_result = fault
            with self.subTest(fault=fault), emulated_hid(dsp) as link:
                session = DspSession(link)
                directory = session.read_presets()
                with self.assertRaisesRegex(DspError, "store_unverified"):
                    session.store_preset(directory.slots[2], "New", overwrite=False, reviewed_active=directory.active)
                self.assertEqual(dsp.requests.count((0x21, (2,))), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_meters()

    def test_mini_usb_store_detects_a_live_rename_during_readback(self):
        from tests.test_mini_settings import mini_usb

        dsp = mini_usb(MINI_FIRMWARE[0]).dsp
        respond = dsp.respond

        def rename_during_dump(request):
            if dsp.received_flash_write and request[3:] == b"\x27\x09":
                dsp.config_overrides[2] = b"Other         "
            return respond(request)

        with patch.object(dsp, "respond", side_effect=rename_during_dump), emulated_hid(dsp) as link:
            session = DspSession(link)
            directory = session.read_presets()
            with self.assertRaisesRegex(DspError, "store_unverified"):
                session.store_preset(directory.slots[1], "Stage", overwrite=False, reviewed_active=directory.active)
            self.assertEqual(dsp.requests.count((0x21, (1,))), 1)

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

    def test_fir_v0113p_reads_usb_directory(self):
        dsp = SimulatedUsb("FIR408 V0113P").dsp
        dsp.preset_flags[18] = 0xFF
        dsp.preset_names[18] = b"Stage"
        dsp.active_slot = 19
        dsp.config_overrides[2] = b"Working".ljust(14, b" ")
        with emulated_hid(dsp) as link:
            session = DspSession(link)
            start = len(dsp.requests)
            directory = session.read_presets()
            self.assertEqual((directory.active.slot, directory.active.name), (19, "Working"))
            self.assertEqual((directory.slots[19].label, directory.slots[19].name), ("U19", "Stage"))
            self.assertFalse(directory.slots[1].occupied)
            self.assertEqual(dsp.requests[start:], [
                (0x14, ()), (0x27, (0,)), (0x22, ()), *((0x29, (index,)) for index in range(19)),
                (0x27, (0,)), (0x14, ()),
            ])

    def test_unoccupied_slots_do_not_send_recall(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            empty = session.read_presets().slots[20]
            with self.assertRaisesRegex(DspError, "preset_empty"):
                session.recall_preset(empty)
            self.assertFalse(any(command == 0x20 for command, _ in peer.dsp.requests))
