"""SoqNFT carrier layer (SoqNFT.md §4.3).

Pure-function tests for the block-builder side: pushing raw content into OP_RETURN outputs,
into witness v6 stack items (post-activation rules: <=80 B per item, <=100 items), and the
carrier-selection ladder. These are the pieces the SoqNFT Lane miner feeds into a block.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from soqindexer import soqnft_carrier as cc  # noqa: E402


class PushDataTests(unittest.TestCase):
    def test_small_push_is_direct(self):
        script = bytes.fromhex(cc.op_return_script(b"hi"))
        self.assertEqual(script[0], 0x6A)
        self.assertEqual(script[1], 2)
        self.assertEqual(script[2:], b"hi")

    def test_pushdata1_above_75(self):
        script = bytes.fromhex(cc.op_return_script(b"x" * 76))
        self.assertEqual(script[1], 0x4C)
        self.assertEqual(script[2], 76)

    def test_pushdata2_above_255(self):
        script = bytes.fromhex(cc.op_return_script(b"x" * 300))
        self.assertEqual(script[1], 0x4D)
        self.assertEqual(script[2] | (script[3] << 8), 300)

    def test_pushdata4_above_65535(self):
        script = bytes.fromhex(cc.op_return_script(b"x" * 70000))
        self.assertEqual(script[1], 0x4E)
        self.assertEqual(int.from_bytes(script[2:6], "little"), 70000)


class ChunkingTests(unittest.TestCase):
    def test_chunk_bytes_even(self):
        self.assertEqual(cc.chunk_bytes(b"abcdef", 2), [b"ab", b"cd", b"ef"])

    def test_chunk_bytes_remainder(self):
        self.assertEqual(cc.chunk_bytes(b"abcde", 2), [b"ab", b"cd", b"e"])

    def test_chunk_bytes_empty(self):
        self.assertEqual(cc.chunk_bytes(b"", 80), [b""])

    def test_chunk_bytes_rejects_bad_size(self):
        with self.assertRaises(ValueError):
            cc.chunk_bytes(b"x", 0)


class OpReturnCarrierTests(unittest.TestCase):
    def test_one_output_per_80_byte_chunk(self):
        scripts = cc.build_op_return_carrier(b"x" * 200, max_chunk=80)
        self.assertEqual(len(scripts), 3)
        for s in scripts:
            self.assertTrue(s.startswith("6a"))

    def test_reassembles_to_original(self):
        data = b"<svg>" + b"y" * 500 + b"</svg>"
        scripts = cc.build_op_return_carrier(data, max_chunk=80)
        joined = b"".join(cc.op_return_payload(s) for s in scripts)
        self.assertEqual(joined, data)


class WitnessV6Tests(unittest.TestCase):
    def test_items_respect_80_byte_limit(self):
        items = cc.build_witness_v6_stack(b"z" * 250)
        self.assertTrue(all(len(it) <= cc.V6_ITEM_SIZE for it in items))
        self.assertEqual(len(items), 4)

    def test_reassembles_to_original(self):
        data = b"w" * 1000
        items = cc.build_witness_v6_stack(data)
        self.assertEqual(b"".join(items), data)

    def test_too_many_items_for_one_input(self):
        # 100 items * 80 B = 8000 B is the per-input policy ceiling.
        with self.assertRaises(ValueError):
            cc.build_witness_v6_stack(b"q" * (cc.V6_ITEM_SIZE * cc.V6_MAX_ITEMS + 1))


class CarrierSelectionTests(unittest.TestCase):
    def test_reference_when_no_lane(self):
        self.assertEqual(cc.select_carrier(0, lane_available=False), cc.CARRIER_REFERENCE)

    def test_small_payload_uses_op_return_with_lane(self):
        self.assertEqual(cc.select_carrier(100, lane_available=True), cc.CARRIER_OP_RETURN)

    def test_large_payload_uses_witness_v6_with_lane(self):
        self.assertEqual(cc.select_carrier(50_000, lane_available=True), cc.CARRIER_WITNESS_V6)

    def test_weight_estimate_op_return_is_4x(self):
        self.assertEqual(cc.estimate_weight(cc.CARRIER_OP_RETURN, 1000), 1000 * 4)

    def test_weight_estimate_witness_is_1x(self):
        self.assertEqual(cc.estimate_weight(cc.CARRIER_WITNESS_V6, 1000), 1000)


if __name__ == "__main__":
    unittest.main()
