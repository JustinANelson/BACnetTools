"""Phase 1: CRCs, frame codec, BACnet decode, stream framer."""

import random
import unittest

from bacnet_tools import bacnet
from bacnet_tools.mstp.crc import _data_step, _header_step, data_crc, header_crc
from bacnet_tools.mstp.frames import TOKEN, build_frame, decode_frame, wire_bytes_for
from bacnet_tools.mstp.framer import StreamFramer


class CrcTests(unittest.TestCase):
    def test_header_crc_residue_is_0x55(self):
        rng = random.Random(1)
        for _ in range(50):
            hdr = bytes(rng.randrange(256) for _ in range(5))
            crc = 0xFF
            for b in hdr + bytes([header_crc(hdr)]):
                crc = _header_step(b, crc)
            self.assertEqual(crc, 0x55)

    def test_data_crc_residue_is_0xF0B8(self):
        rng = random.Random(2)
        for n in range(1, 60):
            data = bytes(rng.randrange(256) for _ in range(n))
            c = data_crc(data)
            crc = 0xFFFF
            for b in data + bytes([c & 0xFF, c >> 8]):
                crc = _data_step(b, crc)
            self.assertEqual(crc, 0xF0B8)

    def test_single_bit_flip_detected(self):
        data = b"hello mstp"
        flipped = bytes([data[0] ^ 1]) + data[1:]
        self.assertNotEqual(data_crc(data), data_crc(flipped))


class FrameTests(unittest.TestCase):
    def test_roundtrip_with_data(self):
        raw = build_frame(5, 10, 3, b"\x01\x04abc")
        f = decode_frame(raw, 42)
        self.assertEqual((f.frame_type, f.dst, f.src, f.length, f.data, f.ts_ns), (5, 10, 3, 5, b"\x01\x04abc", 42))
        self.assertTrue(f.ok)
        self.assertEqual(f.wire_bytes, len(raw))

    def test_token_has_no_data_field(self):
        raw = build_frame(TOKEN, 2, 1)
        self.assertEqual(len(raw), 8)
        self.assertEqual(wire_bytes_for(0), 8)
        self.assertTrue(decode_frame(raw).ok)

    def test_corrupt_data_flagged_but_header_trusted(self):
        f = decode_frame(build_frame(6, 4, 9, b"payload", corrupt_data=True))
        self.assertTrue(f.header_crc_ok)
        self.assertFalse(f.data_crc_ok)
        self.assertEqual(f.src, 9)

    def test_corrupt_header_flagged(self):
        f = decode_frame(build_frame(6, 4, 9, b"payload", corrupt_header=True))
        self.assertFalse(f.header_crc_ok)
        self.assertFalse(f.ok)

    def test_truncated_data_flagged(self):
        raw = build_frame(6, 4, 9, b"payload")
        f = decode_frame(raw[:-4])
        self.assertTrue(f.header_crc_ok)
        self.assertFalse(f.data_crc_ok)

    def test_not_a_frame(self):
        self.assertIsNone(decode_frame(b"\x00\x01\x02"))
        self.assertIsNone(decode_frame(b"\x00" * 12))

    def test_oversize_data_rejected(self):
        with self.assertRaises(ValueError):
            build_frame(6, 1, 2, b"x" * 502)


class FramerTests(unittest.TestCase):
    def test_stream_with_noise_and_split_chunks(self):
        stream = b"\x00\x13" + build_frame(0, 2, 1) + b"\xff" + build_frame(5, 2, 1, b"abc") + build_frame(0, 1, 2)
        fr = StreamFramer()
        out = []
        for i in range(0, len(stream), 3):  # arbitrary chunking
            out += fr.feed(1000 + i, stream[i : i + 3])
        self.assertEqual([(f.frame_type, f.src, f.dst) for f in out], [(0, 1, 2), (5, 1, 2), (0, 2, 1)])
        self.assertTrue(all(f.ok for f in out))
        self.assertGreaterEqual(fr.stats.noise_bytes, 3)

    def test_timestamp_is_first_byte_of_frame(self):
        raw = build_frame(0, 2, 1)
        fr = StreamFramer()
        self.assertEqual(fr.feed(100, raw[:4]), [])
        out = fr.feed(200, raw[4:])
        self.assertEqual(out[0].ts_ns, 100)

    def test_bad_data_crc_emitted_flagged(self):
        fr = StreamFramer()
        out = fr.feed(0, build_frame(6, 2, 1, b"xyz", corrupt_data=True) + build_frame(0, 1, 2))
        self.assertEqual([f.data_crc_ok for f in out], [False, True])
        self.assertEqual(fr.stats.data_crc_errors, 1)

    def test_bad_header_resyncs_to_next_frame(self):
        fr = StreamFramer()
        out = fr.feed(0, build_frame(0, 2, 1, corrupt_header=True) + build_frame(0, 3, 2))
        good = [f for f in out if f.ok]
        self.assertEqual([(f.src, f.dst) for f in good], [(2, 3)])
        self.assertGreaterEqual(fr.stats.header_crc_errors, 1)

    def test_stalled_partial_frame_is_abandoned(self):
        fr = StreamFramer()
        self.assertEqual(fr.feed(0, build_frame(6, 2, 1, b"abcdef")[:12]), [])
        out = fr.flush(500_000_000)
        out += fr.feed(500_000_001, build_frame(0, 5, 4))
        self.assertEqual([(f.src, f.dst) for f in out if f.ok], [(4, 5)])
        self.assertEqual(fr.stats.aborted_frames, 1)

    def test_framer_is_deterministic(self):
        stream = b"".join(build_frame(5, 2, 1, bytes([i]) * (i + 1)) for i in range(20))
        runs = []
        for _ in range(2):
            fr = StreamFramer()
            runs.append([(f.ts_ns, f.data) for f in fr.feed(7, stream)])
        self.assertEqual(runs[0], runs[1])


class BacnetTests(unittest.TestCase):
    def test_i_am_roundtrip(self):
        npdu = bacnet.parse_npdu(bacnet.encode_i_am(1234, 7))
        self.assertIsNone(npdu.network_message)
        self.assertEqual(npdu.dnet, 0xFFFF)
        apdu = bacnet.parse_apdu(npdu.payload)
        self.assertEqual(apdu.service_name, "I-Am")
        info = bacnet.parse_i_am(apdu.body)
        self.assertEqual((info["instance"], info["vendor_id"], info["max_apdu"]), (1234, 7, 480))

    def test_large_vendor_id(self):
        apdu = bacnet.parse_apdu(bacnet.parse_npdu(bacnet.encode_i_am(5, 1000)).payload)
        self.assertEqual(bacnet.parse_i_am(apdu.body)["vendor_id"], 1000)

    def test_who_is(self):
        apdu = bacnet.parse_apdu(bacnet.parse_npdu(bacnet.encode_who_is()).payload)
        self.assertEqual(apdu.service_name, "Who-Is")

    def test_confirmed_request_and_ack_share_invoke_id(self):
        req = bacnet.parse_apdu(bacnet.parse_npdu(bacnet.encode_read_property_request(77, 0, 1)).payload)
        ack = bacnet.parse_apdu(bacnet.parse_npdu(bacnet.encode_read_property_ack(77, 0, 1)).payload)
        self.assertEqual((req.pdu_type, req.invoke_id, req.service_name), (0, 77, "ReadProperty"))
        self.assertEqual((ack.pdu_type, ack.invoke_id), (3, 77))

    def test_network_layer_message(self):
        npdu = bacnet.parse_npdu(bytes([1, 0x80, 0x01, 0x00, 0x05]))
        self.assertEqual(npdu.network_message, 1)

    def test_garbage_is_rejected_not_raised(self):
        for junk in (b"", b"\x02\x00", b"\x01", b"\x01\x20\x00"):
            self.assertIsNone(bacnet.parse_npdu(junk))
        self.assertIsNone(bacnet.parse_apdu(b""))
        self.assertIsNone(bacnet.parse_apdu(b"\x00"))
        self.assertIsNone(bacnet.parse_i_am(b"\x00\x01"))


if __name__ == "__main__":
    unittest.main()
