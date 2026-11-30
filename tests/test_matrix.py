import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.routing import matrix_gain_word
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb


class MatrixTests(unittest.TestCase):
    def test_matrix_fine_steps_follow_the_first_decimal_digit(self):
        for db, raw in ((-0.8999999999999999, 272), (-0.9, 271), (-20.9, 79)):
            self.assertEqual(matrix_gain_word("FIR408 V0113P", db), raw)

    def test_usb_reads_complete_matrix_on_demand_with_unique_blocks(self):
        for firmware, word, expected in (
            ("DSP408 V0104", 0xAA85, (11, 13, 15, 16, 17, 18, 20, 22, 24, 26)),
            ("FIR408 V0113P", 0x0005, (11, 13, 15, 16, 18, 20, 22, 24, 26)),
        ):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                link.dsp.config_overrides = {792: pack("<HHHHH", word, 0, 79, 81, 256)}
                session = DspSession(link)
                link.dsp.requests.clear()
                matrix = session.read_matrix()
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in expected])
                self.assertEqual(len(matrix), 8)
                self.assertEqual(matrix[2].mask, 5)
                self.assertEqual(matrix[2].gains_db, (-60, -20.5, -19.9, -2.4))

    def test_invalid_crosspoint_preserves_routes_and_other_gains_but_blocks_row_edits(self):
        from dsp408_controller.browser_host import BrowserHost

        for firmware, address, gains in (("DSP408 V0104", 584, (280, 281, 79, 0)),
                                          ("FIR408 V0113P", 576, (280, 281, 79, 0)),
                                          ("DSP204 V0104", 304, (280, 281))):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.config_overrides[address] = pack("<" + "H" * (len(gains) + 1), 1, *gains)
                host = BrowserHost()
                host.connect(dict(transport="tcp", address=peer.server_address[0], port=peer.server_address[1]))
                try:
                    matrix = host.read("matrix-json", {})
                    points = matrix["outputs"][0]["inputs"]
                    self.assertEqual([p["enabled"] for p in points], [True] + [False] * (len(gains) - 1))
                    self.assertEqual([p["gain_db"] for p in points], [0.0, None, -20.5, -60.0][:len(gains)])
                    for op, value in (("route", "off"), ("matrix-gain", "InA")):
                        with self.assertRaisesRegex(DspError, "unknown_setting"):
                            host.write(op, dict(channel="Out1", value=value, arg1="-3",
                                               settings_version=matrix["settings_version"]))
                    self.assertFalse(peer.dsp.received_write)
                finally:
                    host.disconnect()

    def test_fir_route_uses_the_full_word_and_preserves_crosspoint_readback(self):
        from dsp408_controller.browser_host import BrowserHost

        with LoopbackDsp("FIR408 V0113P") as peer:
            host = BrowserHost()
            host.connect(dict(transport="tcp", address=peer.server_address[0], port=peer.server_address[1]))
            self.addCleanup(host.disconnect)
            peer.dsp.config_overrides[576] = pack("<5H", 0x0105, 79, 80, 81, 280)
            matrix = host.read("matrix-json", {})
            points = matrix["outputs"][0]["inputs"]
            self.assertEqual([p["enabled"] for p in points], [None] * 4)
            self.assertEqual([p["gain_db"] for p in points], [-20.5, -20.0, -19.9, 0.0])
            for op, value in (("route", "InA"), ("matrix-gain", "InD")):
                with self.assertRaisesRegex(DspError, "unknown_setting"):
                    host.write(op, dict(channel="Out1", value=value, arg1="-4",
                                       settings_version=matrix["settings_version"]))
            self.assertFalse(peer.dsp.received_write)

    def test_lan_writes_confirm_full_split_row_and_firmware_quantization(self):
        for firmware in ("DSP408 V0104", "FIR408 V0113P"):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.config_overrides[792] = pack("<HHHHH", 1, 280, 79, 81, 256)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    row = session.read_matrix()[2]
                    status, actual = session.set_route(6, 9, row)
                    self.assertEqual(status, "verified")
                    self.assertEqual((actual.mask, actual.gains_db), (9, row.gains_db))
                    selected = [(0x27, (15,)), (0x27, (16,))]
                    self.assertEqual(peer.dsp.requests[-5:], [*selected, (0x3A, (6, 9)), *selected])
                    for db, expected_word in ((-20.9, 79), (-20.4, 80), (-19.99, 81), (-6.29, 218)):
                        status, actual = session.set_matrix_gain(6, 3, db, actual)
                        self.assertEqual(status, "verified")
                        self.assertEqual(actual.gains_raw, (280, 79, 81, expected_word))
                        self.assertEqual(peer.dsp.requests[-5:], [
                            *selected, (0x41, (6, 3, expected_word, 0)), *selected,
                        ])

    def test_stale_companion_gain_refreshes_row_without_changing_route(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            before = session.read_matrix()[3]
            peer.dsp.config_overrides[896] = pack("<HHHHH", 0x0100, 280, 0, 0, 0)
            status, after = session.set_route(7, 2, before)
            self.assertEqual(status, "stale")
            self.assertEqual((after.mask, after.gains_db[0]), (0, 0))
            self.assertFalse(peer.dsp.received_write)

    def test_companion_mismatch_makes_acked_route_unverified(self):
        with LoopbackDsp("FIR408 V0113P", write_result="paired-mismatch") as peer:
            peer.dsp.config_overrides[792] = pack("<HHHHH", 1, 220, 180, 280, 80)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                status, row = session.set_route(6, 3, session.read_matrix()[2])
                self.assertEqual(status, "mismatch")
                self.assertEqual((row.mask, row.gains_raw), (3, (221, 180, 280, 80)))
                self.assertEqual(len(session.read_meters()), 12)

    def test_invalid_wire_values_and_unsupported_writes_never_send_edits(self):
        link = SimulatedUsb("FIR408 V0113P")
        link.dsp.config_overrides[576] = pack("<HHHHH", 0x10, 0, 0, 0, 0)
        session = DspSession(link)
        matrix = session.read_matrix()
        self.assertIsNone(matrix[0].mask)
        self.assertEqual(matrix[0].gains_db, (-60,) * 4)
        link.dsp.requests.clear()
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_route(5, 3, matrix[1])
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_matrix_gain(5, 1, -6, matrix[1])
        self.assertEqual(link.dsp.requests, [])

    def test_missing_ack_or_readback_closes_session_without_replaying_matrix_write(self):
        for behavior, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(behavior=behavior), LoopbackDsp("FIR408 V0113P", write_result=behavior) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.failed_readback_blocks = (16,)
                session = DspSession(link)
                before = session.read_matrix()[2]
                with self.assertRaisesRegex(DspError, error):
                    session.set_route(6, 15, before)
                self.assertEqual(peer.dsp.requests.count((0x3A, (6, 15))), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_matrix()


class CompactMatrixTests(unittest.TestCase):
    def prepare(self, peer, outputs):
        from tests.test_compact_meters import set_unlinked_crossovers

        set_unlinked_crossovers(peer.dsp, outputs)
        for output in range(outputs):
            peer.dsp.config_overrides[304 + 100 * output] = pack("<3H", 1, 80, 280)
        peer.dsp.config_overrides[394] = pack("<H", 1 | (1 << (outputs - 1)))
        peer.dsp.config_overrides[394 + 100 * (outputs - 1)] = pack("<H", 0)

    def test_lan_matrix_preserves_linked_companions_on_owner_and_follower_writes(self):
        for firmware, outputs in (("DSP204 V0104", 4), ("DSP204 V0104P", 4),
                                  ("DSP206 V0104", 6), ("DSP206 V0104P", 6)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                self.prepare(peer, outputs)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    last = outputs + 3
                    marker = len(peer.dsp.requests)
                    matrix = session.read_matrix()
                    self.assertEqual(len(matrix), outputs)
                    self.assertEqual(matrix[-1].gains_db, (-20, 0))
                    self.assertEqual(peer.dsp.requests[marker:], [(0x27, (6 + 2 * i,)) for i in range(outputs)])
                    status, follower = session.set_matrix_gain(last, 1, -6.29, matrix[-1])
                    self.assertEqual((status, follower.mask, follower.gains_raw), ("verified", 1, (80, 218)))
                    self.assertEqual(peer.dsp.config_overrides[304], pack("<3H", 1, 80, 280))
                    status, owner = session.set_route(4, 3, matrix[0])
                    self.assertEqual((status, owner.mask, owner.gains_raw), ("verified", 3, (80, 280)))
                    self.assertEqual(session.read_matrix()[-1], follower)
                    for index in (0, 3, last + 1):
                        with self.assertRaisesRegex(DspError, "invalid_matrix_output"):
                            session.set_route(index, 2, owner)
                    with self.assertRaisesRegex(DspError, "invalid_route_mask"):
                        session.set_route(4, 4, owner)
                    with self.assertRaisesRegex(DspError, "invalid_matrix_input"):
                        session.set_matrix_gain(4, 2, -6, owner)
                    self.assertEqual([request for request in peer.dsp.requests if request[0] in (0x3A, 0x41)],
                                     [(0x41, (outputs + 1, 1, 218, 0)), (0x3A, (2, 3))])

    def test_reserved_raw_bits_and_stale_companion_skip_writes(self):
        with LoopbackDsp("DSP204 V0104") as peer:
            self.prepare(peer, 4)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                before = session.read_matrix()[0]
                peer.dsp.config_overrides[304] = pack("<3H", 1, 80, 279)
                status, fresh = session.set_route(4, 3, before)
                self.assertEqual((status, fresh.gains_raw), ("stale", (80, 279)))
                peer.dsp.config_overrides[304] = pack("<3H", 0x8001, 80, 279)
                unknown = session.read_matrix()[0]
                self.assertIsNone(unknown.mask)
                self.assertEqual(unknown.gains_raw, (80, 279))
                self.assertEqual(session.set_route(4, 3, fresh), ("stale", unknown))
                with self.assertRaisesRegex(DspError, "unknown_setting"):
                    session.set_route(4, 3, unknown)
                self.assertFalse(peer.dsp.received_write)

    def test_link_change_or_row_mismatch_after_ack_requires_reconnection(self):
        for fault in ("compact-matrix-links", "paired-mismatch"):
            with self.subTest(fault=fault), LoopbackDsp("DSP206 V0104P", write_result=fault) as peer:
                self.prepare(peer, 6)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    before = session.read_matrix()[0]
                    with self.assertRaisesRegex(DspError, "matrix_unverified"):
                        session.set_route(4, 2, before)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.read_meters()
                    self.assertEqual(sum(command == 0x3A for command, _ in peer.dsp.requests), 1)

    def test_compact_usb_matrix_remains_unavailable(self):
        link = SimulatedUsb("DSP204 V0104")
        session = DspSession(link)
        before = len(link.dsp.requests)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.read_matrix()
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_route(4, 0, None)
        self.assertEqual(len(link.dsp.requests), before)
