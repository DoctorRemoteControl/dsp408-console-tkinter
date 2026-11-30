import unittest
from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dsp408_controller.link_groups import LinkEditStore
from dsp408_controller.links import HidLink, TcpLink
from dsp408_controller.protocol import (
    COMPACT_METER_LAYOUTS, MINI_FIRMWARE, DspError, channel_link_addresses, decode_frame, encode_frame,
)
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedDsp, SimulatedUsb, reply, set_classic_link_bank


FIRMWARES = ("DSP408 V0104", "FIR408 V0115P", "DSP408 V0104P")


class LinkEditingDsp(SimulatedDsp):
    def __init__(self, firmware):
        super().__init__(firmware)
        self.inputs = 2 if firmware in COMPACT_METER_LAYOUTS else 4
        if firmware in MINI_FIRMWARE:
            self.addresses = (38, 62, 86, 110, 184, 258, 332, 406)
        elif self.inputs == 2:
            self.addresses = (154, 294) + channel_link_addresses(firmware, 4)
        else:
            self.addresses = channel_link_addresses(firmware, 0) + channel_link_addresses(firmware, 4)
        for bank in (self.addresses[:self.inputs], self.addresses[self.inputs:]):
            set_classic_link_bank(self, bank, (1 << index for index in range(len(bank))))
        self.drop_link_ack = None
        self.link_side_effect = None

    def respond(self, request):
        if request[3] != 0x3B:
            return super().respond(request)
        channel, mask = request[4:]
        self.requests.append((0x3B, (channel, mask)))
        first = 0 if channel < self.inputs else self.inputs
        address = self.addresses[channel]
        old = int.from_bytes(self.config_overrides[address], 'little')
        self.config_overrides[address] = pack('<H', mask)
        for follower in range(channel + 1, self.inputs if first == 0 else len(self.addresses)):
            if (mask & ~old) & (1 << (follower - first)):
                # Input records on Mini have gain and polarity, but no delay word.
                gain_offset = 4 if self.firmware in MINI_FIRMWARE and not first else 6
                source = self.addresses[channel] - gain_offset
                dest = self.addresses[follower] - gain_offset
                self.config_overrides[dest] = self.config_overrides.get(source, pack('<H', 220))
        if self.link_side_effect is not None:
            self.link_side_effect(self, channel, mask)
        return None if (channel, mask) == self.drop_link_ack else reply(1)


def editing_peer(firmware):
    peer = LoopbackDsp(firmware)
    peer.dsp = LinkEditingDsp(firmware)
    return peer


@contextmanager
def emulated_hid(dsp, endpoint=('/sys/devices/mini', 0)):
    replies = deque()

    def write(_fd, report):
        assert len(report) == 65 and report[0] == 0
        payload = decode_frame(report[1:report[5] + 9])
        response = dsp.respond(payload)
        if response is not None:
            replies.append(encode_frame(response).ljust(64, b'\x00'))
        return len(report)

    def read(_fd, _size):
        if not replies:
            raise TimeoutError
        return replies.popleft()

    with patch('dsp408_controller.links.wait_hid'), \
         patch('dsp408_controller.links.os.write', side_effect=write), \
         patch('dsp408_controller.links.os.read', side_effect=read):
        yield HidLink(17, endpoint)


def edit_requests(dsp, start=0):
    return [(command, args) for command, args in dsp.requests[start:] if command in (0x3B, 0x12)]


class LinkGroupEditTests(unittest.TestCase):
    def test_create_and_dissolve_send_leader_first_and_verify_both_banks(self):
        for firmware in FIRMWARES:
            with self.subTest(firmware=firmware), editing_peer(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    start = len(peer.dsp.requests)
                    peer.dsp.config_overrides[peer.dsp.addresses[5] - 6] = pack('<H', 210)
                    plan = session.plan_link_edit('create', (11, 5, 7))
                    self.assertEqual(plan.edit.members, (5, 7, 11))
                    self.assertEqual(edit_requests(peer.dsp, start), [])
                    groups = session.apply_link_edit(plan)
                    self.assertEqual(groups[11].members, (5, 7, 11))
                    self.assertEqual(groups[0].members, (0,))
                    self.assertEqual(edit_requests(peer.dsp, start), [
                        (0x3B, (5, 138)), (0x3B, (7, 0)), (0x3B, (11, 0)), (0x12, ()),
                    ])
                    self.assertEqual(peer.dsp.config_overrides[peer.dsp.addresses[11] - 6], pack('<H', 210))
                    if firmware == FIRMWARES[0]:
                        self.assertEqual(session.settings[11].gain_db, -7)
                    start = len(peer.dsp.requests)
                    plan = session.plan_link_edit('dissolve', (11,))
                    self.assertEqual(plan.edit.members, (5, 7, 11))
                    groups = session.apply_link_edit(plan)
                    self.assertEqual(groups[11].members, (11,))
                    self.assertEqual(edit_requests(peer.dsp, start), [
                        (0x3B, (5, 2)), (0x3B, (7, 8)), (0x3B, (11, 128)), (0x12, ()),
                    ])
                    self.assertEqual(peer.dsp.config_overrides[peer.dsp.addresses[11] - 6], pack('<H', 210))

    def test_compact_groups_use_dense_wire_selectors_and_both_visible_banks(self):
        for firmware, profile in COMPACT_METER_LAYOUTS.items():
            with self.subTest(firmware=firmware), editing_peer(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    last = profile.output_count + 3
                    view = session.read_editable_link_groups()
                    self.assertEqual(view[1].members, (1,))
                    self.assertEqual(view[last].members, (last,))
                    self.assertIsNone(view[2])
                    start = len(peer.dsp.requests)
                    for members in ((0, 1), (4, last)):
                        session.apply_link_edit(session.plan_link_edit('create', members))
                        self.assertEqual(session.read_editable_link_groups()[members[-1]].members, members)
                    self.assertEqual(edit_requests(peer.dsp, start), [
                        (0x3B, (0, 3)), (0x3B, (1, 0)), (0x12, ()),
                        (0x3B, (2, 1 | (1 << (last - 4)))), (0x3B, (last - 2, 0)), (0x12, ()),
                    ])
                    self.assertIn((0x27, (profile.block_count - 1,)), peer.dsp.requests[start:])

    def test_verified_mini_profiles_use_checked_hid_reports_and_keep_local_fields(self):
        for firmware in MINI_FIRMWARE:
            with self.subTest(firmware=firmware):
                dsp = LinkEditingDsp(firmware)
                dsp.active_slot = 30
                dsp.config_overrides[112] = b'Out One '
                dsp.config_overrides[334] = b'Out Four' + pack('<H', 8)
                with emulated_hid(dsp) as link:
                    session = DspSession(link)
                    plan = session.plan_link_edit('create', (4, 7))
                    self.assertEqual(plan.active_slot, 30)
                    groups = session.apply_link_edit(plan)
                    self.assertEqual(groups[7].members, (4, 7))
                    self.assertEqual(dsp.config_overrides[334], b'Out Four' + pack('<H', 8))
                    plan = session.plan_link_edit('dissolve', (7,))
                    self.assertEqual(session.apply_link_edit(plan)[7].members, (7,))
                self.assertEqual(edit_requests(dsp), [
                    (0x3B, (4, 9)), (0x3B, (7, 0)), (0x12, ()),
                    (0x3B, (4, 1)), (0x3B, (7, 8)), (0x12, ()),
                ])

    def test_mini_padding_does_not_enable_checked_link_actions(self):
        from dsp408_controller.browser_host import BrowserHost

        for firmware in MINI_FIRMWARE:
            for identity in (" " + firmware, firmware + " ", firmware + "\x00"):
                dsp = LinkEditingDsp(firmware)
                dsp.firmware = identity
                host = BrowserHost()
                with (self.subTest(identity=identity), emulated_hid(dsp) as usb,
                      patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__")):
                    host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
                    self.assertFalse(host.read("capabilities", {})["link_edit"])
                    with self.assertRaisesRegex(DspError, "read_only"):
                        host.session.plan_link_edit("create", (4, 7))
                    self.assertFalse(edit_requests(dsp))
                    host.disconnect()

    def test_mini_hid_rejects_rows_which_cannot_belong_to_the_selected_owner(self):
        link = HidLink(17)
        with patch.object(link, "_send_report") as send:
            for selector, mask in ((1, 1), (5, 3), (0, 2), (7, 12)):
                with self.subTest(selector=selector, mask=mask), self.assertRaisesRegex(DspError, "unsupported_usb_request"):
                    link.send_mini_link_edit(bytes((0, 1, 3, 0x3B, selector, mask)), 1, firmware=MINI_FIRMWARE[0])
            send.assert_not_called()

    def test_preview_rejects_mixed_duplicate_linked_or_invalid_banks(self):
        with editing_peer(FIRMWARES[0]) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            start = len(peer.dsp.requests)
            for operation, selection in (('create', (0, 4)), ('create', (0, 0)), ('create', (0,)),
                                         ('create', (0, 12)), ('dissolve', (0,)), ('dissolve', (0, 3))):
                with self.subTest(operation=operation, selection=selection):
                    with self.assertRaisesRegex(DspError, 'link_edit_selection'):
                        session.plan_link_edit(operation, selection)
            set_classic_link_bank(peer.dsp, peer.dsp.addresses[:4], (9, 2, 4, 0))
            with self.assertRaisesRegex(DspError, 'link_edit_selection'):
                session.plan_link_edit('create', (0, 1))
            peer.dsp.config_overrides[peer.dsp.addresses[11]] = pack('<H', 0)
            with self.assertRaisesRegex(DspError, 'link_edit_groups_invalid'):
                session.plan_link_edit('dissolve', (0,))
            self.assertEqual(edit_requests(peer.dsp, start), [])

    def test_read_only_firmware_and_usb_cannot_preview_or_send_link_writes(self):
        for firmware in ('FIR408 V0113P',):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    start = len(peer.dsp.requests)
                    with self.assertRaisesRegex(DspError, 'read_only'):
                        session.plan_link_edit('create', (0, 3))
                    self.assertEqual(peer.dsp.requests[start:], [])
        for firmware in FIRMWARES:
            usb = SimulatedUsb(firmware)
            with self.assertRaisesRegex(DspError, 'read_only'):
                DspSession(usb).plan_link_edit('create', (0, 3))

    def test_slot_endpoint_firmware_and_every_original_byte_are_bound_to_preview(self):
        with editing_peer(FIRMWARES[0]) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            plan = session.plan_link_edit('create', (0, 3))
            start = len(peer.dsp.requests)
            for unrelated in (replace(plan, endpoint=('127.0.0.1', 1)), replace(plan, firmware=FIRMWARES[1])):
                with self.assertRaisesRegex(DspError, 'link_edit_device'):
                    session.apply_link_edit(unrelated, resume=True)
            self.assertEqual(peer.dsp.requests[start:], [])
            peer.dsp.active_slot = 1
            with self.assertRaisesRegex(DspError, 'link_edit_stale'):
                session.apply_link_edit(plan)
            peer.dsp.active_slot = 0
            peer.dsp.config_overrides[peer.dsp.addresses[3] - 6] = pack('<H', 15)
            with self.assertRaisesRegex(DspError, 'link_edit_stale'):
                session.apply_link_edit(plan, resume=True)
            self.assertEqual(edit_requests(peer.dsp, start), [])

    def test_bad_ack_stops_and_saved_plan_resumes_only_the_remaining_rows(self):
        for firmware in FIRMWARES:
            with self.subTest(firmware=firmware), editing_peer(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    plan = session.plan_link_edit('create', (0, 1, 3))
                    start = len(peer.dsp.requests)
                    peer.reply_overrides[(0x3B, (0, 11))] = encode_frame(reply(1, b'wrong'))
                    with self.assertRaisesRegex(DspError, 'link_edit_interrupted'):
                        session.apply_link_edit(plan)
                    with self.assertRaisesRegex(DspError, 'reconnect_required'):
                        session.read_link_groups()
                    self.assertEqual(edit_requests(peer.dsp, start), [(0x3B, (0, 11))])
                with TemporaryDirectory() as directory:
                    store = LinkEditStore(Path(directory))
                    store.save(plan)
                    self.assertEqual(store.load(plan.endpoint), plan)
                    with self.assertRaises(FileExistsError):
                        store.save(plan)
                    with TcpLink.open(*peer.server_address) as link:
                        session = DspSession(link, pending_link_edit=True)
                        self.assertEqual(edit_requests(peer.dsp, start), [(0x3B, (0, 11))])
                        self.assertEqual(session.read_link_groups()[:4], (None,) * 4)
                        with self.assertRaisesRegex(DspError, 'link_edit_stale'):
                            session.apply_link_edit(plan)
                        peer.dsp.config_overrides[5] = b'changed'
                        with self.assertRaisesRegex(DspError, 'link_edit_stale'):
                            session.apply_link_edit(plan, resume=True)
                        peer.dsp.config_overrides[5] = bytes(7)
                        self.assertEqual(session.apply_link_edit(store.load(plan.endpoint), resume=True)[3].members,
                                         (0, 1, 3))
                    store.remove(plan.endpoint)
                    self.assertIsNone(store.load(plan.endpoint))
                self.assertEqual(edit_requests(peer.dsp, start), [
                    (0x3B, (0, 11)), (0x3B, (1, 0)), (0x3B, (3, 0)), (0x12, ()),
                ])

    def test_resume_rejects_changed_follower_name_or_routing(self):
        with editing_peer(FIRMWARES[0]) as peer:
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                plan = session.plan_link_edit('create', (4, 11))
                peer.reply_overrides[(0x3B, (4, 129))] = encode_frame(reply(1, b'wrong'))
                with self.assertRaisesRegex(DspError, 'link_edit_interrupted'):
                    session.apply_link_edit(plan)
            start = len(peer.dsp.requests)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link, pending_link_edit=True)
                for address in (1304, 1312):
                    with self.subTest(address=address):
                        peer.dsp.config_overrides[address] = b'changed!'
                        with self.assertRaisesRegex(DspError, 'link_edit_stale'):
                            session.apply_link_edit(plan, resume=True)
                        del peer.dsp.config_overrides[address]
                self.assertEqual(edit_requests(peer.dsp, start), [])

    def test_ack_loss_after_completion_resends_only_completion_on_explicit_resume(self):
        with editing_peer(FIRMWARES[0]) as peer:
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                plan = session.plan_link_edit('create', (0, 3))
                start = len(peer.dsp.requests)
                peer.reply_overrides[(0x12, ())] = encode_frame(reply(1, b'wrong'))
                with self.assertRaisesRegex(DspError, 'link_edit_interrupted'):
                    session.apply_link_edit(plan)
                self.assertEqual(edit_requests(peer.dsp, start), [(0x3B, (0, 9)), (0x3B, (3, 0)), (0x12, ())])
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link, pending_link_edit=True)
                session.apply_link_edit(plan, resume=True)
            self.assertEqual(edit_requests(peer.dsp, start), [
                (0x3B, (0, 9)), (0x3B, (3, 0)), (0x12, ()), (0x12, ()),
            ])

    def test_other_bank_mismatch_after_ack_stops_before_follower_or_completion(self):
        with editing_peer(FIRMWARES[0]) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            plan = session.plan_link_edit('create', (0, 3))
            start = len(peer.dsp.requests)
            peer.dsp.link_side_effect = lambda dsp, *_: dsp.config_overrides.update({dsp.addresses[11]: pack('<H', 0)})
            with self.assertRaisesRegex(DspError, 'link_edit_interrupted'):
                session.apply_link_edit(plan)
            self.assertEqual(edit_requests(peer.dsp, start), [(0x3B, (0, 9))])

    def test_fir_budget_uses_projected_banks_and_exactly_4096_is_allowed(self):
        with editing_peer(FIRMWARES[1]) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            start = len(peer.dsp.requests)
            peer.dsp.config_overrides.update({
                142: pack('<HH', 512, 0), 280: pack('<HH', 1024, 0), 418: pack('<HH', 1024, 0x100),
                586: pack('<H', 0x100), 596: b'\x04', 602: pack('<H', 1792),
                694: pack('<H', 1), 704: b'\x02', 710: pack('<H', 0),
            })
            self.assertEqual(session.plan_link_edit('create', (0, 3)).fir_taps, 4096)
            peer.dsp.config_overrides[602] = pack('<H', 1793)
            with self.assertRaisesRegex(DspError, 'link_edit_budget.*4097'):
                session.plan_link_edit('create', (0, 3))
            self.assertEqual(edit_requests(peer.dsp, start), [])


if __name__ == '__main__':
    unittest.main()
