"""Sat-range and inscription tracking tests (Ordinals-style ownership)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _base import PG_URL, open_test_db  # noqa: E402
from soqindexer import chain, cli, inscriptions  # noqa: E402

ADDR_A = "sq1testalice000000000000000000000000000"
ADDR_B = "sq1testbob00000000000000000000000000000"
ADDR_C = "sq1testcarol000000000000000000000000000"
ADDR_D = "sq1testdave0000000000000000000000000000"


def out(value, address):
    return {"value": value, "scriptPubKey": {"type": "witness_v1_scripthash", "addresses": [address]}}


def tx(txid, outputs, inputs=None, coinbase=False, witness=None):
    if coinbase:
        vin = [{"coinbase": "03deadbeef"}]
    else:
        vin = [{"txid": prev_txid, "vout": vout} for prev_txid, vout in inputs]
        if witness:
            vin[0]["txinwitness"] = [witness]
    return {"txid": txid, "vin": vin, "vout": outputs}


def block(height, txs, previous="0" * 64):
    return {
        "height": height,
        "hash": "b%063d" % height,
        "previousblockhash": previous,
        "time": 1_700_000_000 + height * 60,
        "size": 500 + height,
        "difficulty": 1000.0,
        "tx": txs,
    }


class SatTrackingTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = open_test_db(self.tmp.name)
        # The CLI tests pass `--db`; on the PostgreSQL CI job the data lives in PG, so point
        # the CLI at the same DB instead of the (empty) SQLite file.
        self.db_path = PG_URL or os.path.join(self.tmp.name, "test.db")
        self.utxo = {}

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def apply(self, height, txs, previous="0" * 64):
        chain.process_block(self.conn, block(height, txs, previous), height, self.utxo)

    def row(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def rows(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, params)]

    def test_coinbase_assigns_contiguous_sat_ranges(self):
        self.apply(0, [tx("cb0", [out(30.0, ADDR_A), out(20.0, ADDR_B)], coinbase=True)])
        r0 = self.row("SELECT start_sat,end_sat FROM sat_ranges WHERE txid='cb0' AND vout=0")
        r1 = self.row("SELECT start_sat,end_sat FROM sat_ranges WHERE txid='cb0' AND vout=1")
        self.assertEqual((r0["start_sat"], r0["end_sat"]), (0, 30_00000000))
        self.assertEqual((r1["start_sat"], r1["end_sat"]), (30_00000000, 50_00000000))

    def test_transfer_moves_sat_ranges_fifo(self):
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("spend1", [out(20.0, ADDR_B), out(29.0, ADDR_C)], inputs=[("cb0", 0)])],
                   previous="b%063d" % 0)
        r0 = self.row("SELECT start_sat,end_sat FROM sat_ranges WHERE txid='spend1' AND vout=0")
        r1 = self.row("SELECT start_sat,end_sat FROM sat_ranges WHERE txid='spend1' AND vout=1")
        self.assertEqual((r0["start_sat"], r0["end_sat"]), (0, 20_00000000))
        self.assertEqual((r1["start_sat"], r1["end_sat"]), (20_00000000, 49_00000000))
        spent = self.row("SELECT spent_by_txid,spent_height FROM sat_ranges WHERE txid='cb0' AND vout=0")
        self.assertEqual(spent["spent_by_txid"], "spend1")
        self.assertEqual(spent["spent_height"], 1)

    def test_inscription_binds_to_pointer_and_follows_sat(self):
        env = inscriptions.encode_envelope(b"hello", "text/plain")
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("ins1", [out(30.0, ADDR_B), out(19.0, ADDR_C)],
                          inputs=[("cb0", 0)], witness=env.hex())],
                   previous="b%063d" % 0)
        row = self.row("SELECT * FROM inscriptions WHERE txid='ins1'")
        self.assertIsNotNone(row)
        self.assertEqual(row["sat"], 0)
        self.assertEqual(row["address"], ADDR_B)
        self.assertEqual(row["vout"], 0)
        self.assertEqual(row["content_type"], "text/plain")
        self.assertEqual(row["content"], b"hello".hex())
        self.assertEqual(row["content_len"], 5)

        self.apply(2, [tx("ins2", [out(30.0, ADDR_D)], inputs=[("ins1", 0)])],
                   previous="b%063d" % 1)
        row = self.row("SELECT * FROM inscriptions WHERE txid='ins1'")
        self.assertEqual(row["address"], ADDR_D)
        self.assertEqual(row["vout"], 0)
        tr = self.rows("SELECT * FROM inscription_transfers WHERE inscription_id=?", (row["inscription_id"],))
        self.assertEqual(len(tr), 1)
        self.assertEqual(tr[0]["from_address"], ADDR_B)
        self.assertEqual(tr[0]["to_address"], ADDR_D)
        self.assertEqual(tr[0]["height"], 2)

    def test_binary_parent_encodes_like_ordinals(self):
        iid = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1fi0"
        env = inscriptions.encode_envelope(b"child", "text/plain", parent=iid)
        self.assertEqual(inscriptions.decode_envelope(env)["parent"], iid)
        self.assertEqual(inscriptions.parse_inscription_id(bytes.fromhex(
            "1f1e1d1c1b1a191817161514131211100f0e0d0c0b0a09080706050403020100")), iid)
        self.assertEqual(inscriptions.decode_envelope(
            inscriptions.encode_envelope(b"x", parent="col1i0"))["parent"], "col1i0")

    def test_collection_groups_children(self):
        col = inscriptions.encode_envelope(b"collection meta", "text/plain")
        item1 = inscriptions.encode_envelope(b"item1", "image/png", parent="col1i0")
        item2 = inscriptions.encode_envelope(b"item2", "image/png", parent="col1i0")
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("col1", [out(50.0, ADDR_B)], inputs=[("cb0", 0)], witness=col.hex())],
                   previous="b%063d" % 0)
        self.apply(2, [tx("item1", [out(50.0, ADDR_C)], inputs=[("col1", 0)], witness=item1.hex())],
                   previous="b%063d" % 1)
        self.apply(3, [tx("item2", [out(50.0, ADDR_D)], inputs=[("item1", 0)], witness=item2.hex())],
                   previous="b%063d" % 2)

        collections = self.rows("SELECT parent, COUNT(*) n FROM inscriptions WHERE parent IS NOT NULL GROUP BY parent")
        self.assertEqual([(c["parent"], c["n"]) for c in collections], [("col1i0", 2)])
        from soqindexer import collections as col_mod
        listed = col_mod.list_collections(self.conn)
        self.assertEqual(listed[0]["collection_id"], "col1i0")
        self.assertEqual(listed[0]["child_count"], 2)
        parent, items = col_mod.get_collection(self.conn, "col1i0")
        self.assertEqual(parent["inscription_id"], "col1i0")
        self.assertEqual([i["inscription_id"] for i in items], ["item1i0", "item2i0"])
        self.assertEqual(col_mod.ancestors(self.conn, "item2i0"), ["col1i0"])

    def test_parent_requires_spending_parent_sat(self):
        col = inscriptions.encode_envelope(b"collection meta", "text/plain")
        fake = inscriptions.encode_envelope(b"fake", "text/plain", parent="col1i0")
        self.apply(0, [tx("cb0", [out(30.0, ADDR_A), out(20.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("col1", [out(30.0, ADDR_B)], inputs=[("cb0", 0)], witness=col.hex())],
                   previous="b%063d" % 0)
        self.apply(2, [tx("fake", [out(20.0, ADDR_C)], inputs=[("cb0", 1)], witness=fake.hex())],
                   previous="b%063d" % 1)
        row = self.row("SELECT parent FROM inscriptions WHERE txid='fake'")
        self.assertIsNone(row["parent"])
        self.assertEqual(self.row("SELECT COUNT(*) n FROM inscriptions WHERE parent='col1i0'")["n"], 0)

    def test_cli_collections(self):
        col = inscriptions.encode_envelope(b"collection meta", "text/plain")
        item = inscriptions.encode_envelope(b"item", "image/png", parent="col1i0")
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("col1", [out(50.0, ADDR_B)], inputs=[("cb0", 0)], witness=col.hex())],
                   previous="b%063d" % 0)
        self.apply(2, [tx("item1", [out(50.0, ADDR_C)], inputs=[("col1", 0)], witness=item.hex())],
                   previous="b%063d" % 1)
        rc, text = self._cli("collections", "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        rows = json.loads(text)
        self.assertEqual(rows[0]["collection_id"], "col1i0")
        self.assertEqual(rows[0]["child_count"], 1)

        rc, text = self._cli("collection", "col1i0", "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        data = json.loads(text)
        self.assertEqual(data["collection"]["inscription_id"], "col1i0")
        self.assertEqual([i["inscription_id"] for i in data["items"]], ["item1i0"])

    def test_properties_traits_are_indexed(self):
        props = inscriptions.encode_properties(
            {"Background": "Blue", "Supply": 10, "Shiny": True}, title="DEMOCATS")
        env = inscriptions.encode_envelope(b"<svg/>", "image/svg+xml", properties=props)
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("art1", [out(50.0, ADDR_B)], inputs=[("cb0", 0)], witness=env.hex())],
                   previous="b%063d" % 0)
        rows = self.rows("SELECT name, value, value_type FROM traits ORDER BY name")
        self.assertEqual([(r["name"], r["value"], r["value_type"]) for r in rows],
                         [("Background", "Blue", "text"), ("Shiny", "true", "bool"),
                          ("Supply", "10", "number")])
        stored = self.row("SELECT properties FROM inscriptions WHERE txid='art1'")
        self.assertEqual(stored["properties"], props.hex())
        rc, text = self._cli("traits", "art1i0", "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(text)["traits"]["Background"], "Blue")

    def test_properties_split_round_trip(self):
        big = inscriptions.encode_properties({("t%d" % i): ("v" * 100) for i in range(20)}, title="Big")
        self.assertGreater(len(big), 520)
        env = inscriptions.encode_envelope(b"x", "image/png", properties=big)
        decoded = inscriptions.decode_envelope(env)
        self.assertEqual(decoded["properties"], big)
        self.assertEqual(inscriptions.properties_traits(decoded["properties"])["t0"], "v" * 100)

    def test_chunked_content_reassembles_in_order(self):
        import hashlib
        data = b"AAAAAAAA" + b"BBBBBBBBBBBB"
        h = hashlib.sha256(data).hexdigest()
        c0 = inscriptions.encode_envelope(b"AAAAAAAA", "image/png",
                                          content_hash=bytes.fromhex(h), chunk_index=0, chunk_count=2)
        c1 = inscriptions.encode_envelope(b"BBBBBBBBBBBB", "image/png",
                                          content_hash=bytes.fromhex(h), chunk_index=1, chunk_count=2)
        self.apply(1, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(2, [tx("cb1", [out(50.0, ADDR_A)], coinbase=True),
                       tx("ins0", [out(30.0, ADDR_B)], inputs=[("cb0", 0)], witness=c0.hex())],
                   previous="b%063d" % 1)
        self.assertIsNone(self.row("SELECT content FROM inscription_content WHERE content_hash=?", (h,)))
        self.apply(3, [tx("cb2", [out(50.0, ADDR_A)], coinbase=True),
                       tx("ins1", [out(30.0, ADDR_C)], inputs=[("cb1", 0)], witness=c1.hex())],
                   previous="b%063d" % 2)
        r = self.row("SELECT content, size, complete FROM inscription_content WHERE content_hash=?", (h,))
        self.assertIsNotNone(r)
        self.assertEqual(r["content"], data.hex())
        self.assertEqual(r["size"], len(data))
        self.assertEqual(r["complete"], 1)

    def test_rollback_removes_traits(self):
        props = inscriptions.encode_properties({"Rarity": "Rare"})
        env = inscriptions.encode_envelope(b"x", "image/png", properties=props)
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("art1", [out(50.0, ADDR_B)], inputs=[("cb0", 0)], witness=env.hex())],
                   previous="b%063d" % 0)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM traits")["n"], 1)
        chain.rollback_to(self.conn, 0, self.utxo)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM traits")["n"], 0)

    def test_reset_chain_clears_sat_layer(self):
        env = inscriptions.encode_envelope(b"hello", "text/plain")
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("ins1", [out(30.0, ADDR_B)], inputs=[("cb0", 0)], witness=env.hex())],
                   previous="b%063d" % 0)
        self.assertGreater(self.row("SELECT COUNT(*) n FROM inscriptions")["n"], 0)
        chain.reset_chain(self.conn)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM inscriptions")["n"], 0)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM sat_ranges")["n"], 0)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM inscription_transfers")["n"], 0)

    def _cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(list(argv))
        return rc, buf.getvalue()

    def test_cli_inscriptions_and_sat_queries(self):
        env = inscriptions.encode_envelope(b"hello", "text/plain")
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("ins1", [out(30.0, ADDR_B), out(19.0, ADDR_C)],
                          inputs=[("cb0", 0)], witness=env.hex())],
                   previous="b%063d" % 0)
        rc, text = self._cli("inscriptions", "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        rows = json.loads(text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["address"], ADDR_B)
        self.assertEqual(rows[0]["content_type"], "text/plain")

        rc, text = self._cli("inscription", rows[0]["inscription_id"], "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        one = json.loads(text)[0]
        self.assertEqual(one["content"], b"hello".hex())

        rc, text = self._cli("sat", "0", "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        sat = json.loads(text)
        self.assertEqual(sat["range"]["txid"], "ins1")
        self.assertEqual(sat["inscriptions"][0]["address"], ADDR_B)

        rc, text = self._cli("sats", "ins1", "--vout", "0", "--db", self.db_path, "--json")
        self.assertEqual(rc, 0)
        ranges = json.loads(text)
        self.assertEqual(len(ranges), 1)
        self.assertEqual((ranges[0]["start_sat"], ranges[0]["end_sat"]), (0, 30_00000000))

    def test_rollback_restores_inscription_owner_and_removes_ranges(self):
        env = inscriptions.encode_envelope(b"hello", "text/plain")
        self.apply(0, [tx("cb0", [out(50.0, ADDR_A)], coinbase=True)])
        self.apply(1, [tx("ins1", [out(30.0, ADDR_B), out(19.0, ADDR_C)],
                          inputs=[("cb0", 0)], witness=env.hex())],
                   previous="b%063d" % 0)
        self.apply(2, [tx("ins2", [out(30.0, ADDR_D)], inputs=[("ins1", 0)])],
                   previous="b%063d" % 1)
        chain.rollback_to(self.conn, 1, self.utxo)
        row = self.row("SELECT * FROM inscriptions WHERE txid='ins1'")
        self.assertEqual(row["address"], ADDR_B)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM inscription_transfers")["n"], 0)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM sat_ranges WHERE txid='ins2'")["n"], 0)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM sat_ranges WHERE txid='ins1'")["n"], 2)

        chain.rollback_to(self.conn, 0, self.utxo)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM inscriptions")["n"], 0)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM sat_ranges WHERE txid='ins1'")["n"], 0)
        spent = self.row("SELECT spent_by_txid FROM sat_ranges WHERE txid='cb0' AND vout=0")
        self.assertIsNone(spent["spent_by_txid"])

if __name__ == "__main__":
    unittest.main()
