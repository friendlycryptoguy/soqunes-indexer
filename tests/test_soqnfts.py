"""SoqNFT content commitment codec (SoqNFT.md §4.2).

Pure-codec tests: SHA-256 <-> four 64-bit words, commitment round-trip, mint compatibility,
optional label, and that the commitment still fits the 83 B standard OP_RETURN script.
"""
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from soqindexer import codec  # noqa: E402


class SoqNFTCodecTests(unittest.TestCase):
    def setUp(self):
        self.content = b"<svg>hello</svg>" * 10
        self.digest = hashlib.sha256(self.content).digest()
        self.token_id = (50000 << 32) | 7

    def test_sha256_word_round_trip(self):
        words = codec.sha256_int_words(self.digest)
        self.assertEqual(len(words), 4)
        self.assertTrue(all(0 <= w < 2 ** 64 for w in words))
        self.assertEqual(codec.int_words_to_sha256(words), self.digest)

    def test_all_ones_words_round_trip_through_leb128(self):
        digest = b"\xff" * 32
        script = codec.soqnft_encode_mint(self.token_id, digest, 0, 1,
                                           codec.SOQNFT_CARRIER["reference"])
        self.assertEqual(codec.soqnft_decode_script(script)["content_hash"], digest)

    def test_commitment_round_trip(self):
        script = codec.soqnft_encode_mint(
            self.token_id, self.digest, 2, len(self.content),
            codec.SOQNFT_CARRIER["op_return"], label=7)
        got = codec.soqnft_decode_script(script)
        self.assertEqual(got["token_id"], self.token_id)
        self.assertEqual(got["content_hash"], self.digest)
        self.assertEqual(got["content_type"], 2)
        self.assertEqual(got["content_len"], len(self.content))
        self.assertEqual(got["carrier"], codec.SOQNFT_CARRIER["op_return"])
        self.assertEqual(got["chunk_count"], 1)
        self.assertEqual(got["chunk_index"], 0)
        self.assertEqual(got["label"], 7)

    def test_label_is_optional(self):
        script = codec.soqnft_encode_mint(self.token_id, self.digest, 0, 1, 0)
        self.assertIsNone(codec.soqnft_decode_script(script)["label"])

    def test_mint_without_commitment_is_not_a_soqnft(self):
        script = codec.soqunes_encode_mint(self.token_id)
        self.assertIsNone(codec.soqnft_decode_script(script))

    def test_commitment_still_parses_as_a_plain_mint(self):
        script = codec.soqnft_encode_mint(self.token_id, self.digest, 2, 123, 1)
        decoded = codec.decode_soqunes(bytes.fromhex(script))
        self.assertEqual(decoded["kind"], "MINT")
        self.assertEqual(decoded["token_id"], self.token_id)

    def test_malformed_script_is_none(self):
        self.assertIsNone(codec.soqnft_decode_script("deadbeef"))
        self.assertIsNone(codec.soqnft_decode_script("6a5d"))

    def test_largest_commitment_fits_standard_op_return(self):
        script = codec.soqnft_encode_mint(
            self.token_id, self.digest, 5, 4_000_000,
            codec.SOQNFT_CARRIER["op_return"], chunk_count=255, chunk_index=254,
            label=26 ** 8)
        self.assertLessEqual(len(bytes.fromhex(script)), 83)

    def test_carrier_enum(self):
        self.assertEqual(codec.SOQNFT_CARRIER,
                         {"reference": 0, "op_return": 1, "witness_v6": 2, "witness_v12_16": 3})


class SoqNFTContentTypeTests(unittest.TestCase):
    def test_names_map_to_ids(self):
        self.assertEqual(codec.content_type_id("svg"), codec.CONTENT_TYPE["svg"])
        self.assertEqual(codec.content_type_id("JSON"), codec.CONTENT_TYPE["json"])

    def test_unknown_name_is_none(self):
        self.assertIsNone(codec.content_type_id("nosuchtype"))

    def test_id_to_mime(self):
        self.assertEqual(codec.content_type_mime(codec.CONTENT_TYPE["svg"]), "image/svg+xml")
        self.assertEqual(codec.content_type_mime(codec.CONTENT_TYPE["png"]), "image/png")

    def test_unknown_id_is_octet_stream(self):
        self.assertEqual(codec.content_type_mime(999), "application/octet-stream")
        self.assertEqual(codec.content_type_mime(-1), "application/octet-stream")

    def test_round_trip_ids(self):
        for name, tid in codec.CONTENT_TYPE.items():
            self.assertEqual(codec.CONTENT_TYPE_NAME[tid], name)
            self.assertEqual(codec.content_type_id(name), tid)

    def test_every_id_has_a_mime(self):
        for tid in codec.CONTENT_TYPE.values():
            self.assertIn(tid, codec.CONTENT_TYPE_MIME)


if __name__ == "__main__":
    unittest.main()