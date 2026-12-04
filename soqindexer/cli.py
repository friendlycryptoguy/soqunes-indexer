"""soqindexer command line.

  soqindexer run      [--db URL] [--rpc URL] [--poll N] [--batch N] [--max-rollback N]
  soqindexer mempool  [--db URL] [--rpc URL] [--poll N]
  soqindexer status   [--db URL]
  soqindexer reindex  [--db URL]            # drop chain + protocol state (next `run` rebuilds)
  soqindexer rollback --to HEIGHT [--db URL]
  soqindexer inscriptions [--address ADDR] [--id ID] [--limit N] [--json] [--db URL]
  soqindexer inscription  INSCRIPTION_ID [--json] [--db URL]
  soqindexer sat          SAT [--json] [--db URL]
  soqindexer sats         TXID [--vout N] [--json] [--db URL]
  soqindexer collections  [--min-items N] [--limit N] [--offset N] [--json] [--db URL]
  soqindexer collection   INSCRIPTION_ID [--json] [--db URL]
  soqindexer traits       INSCRIPTION_ID [--json] [--db URL]

Environment: SOQINDEXER_DB (or SOQUNES_DB), SOQ_RPC_URL, SOQ_RPC_USER, SOQ_RPC_PASSWORD, SOQINDEXER_LOG.
"""
import argparse
import json
import logging
import os
import sys

from . import __version__, chain, mempool, runner, schema
from .accounting import get_meta
from .collections import ancestors, child_count, get_collection, list_collections
from .db import Database, default_url
from .rpc import SoqRpc


def _parser():
    p = argparse.ArgumentParser(prog="soqindexer", description="Soqucoin chain + Soqunes protocol indexer")
    p.add_argument("--version", action="version", version="soqindexer %s" % __version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, rpc=True):
        sp.add_argument("--db", default=default_url(), help="sqlite path or postgres:// URL")
        sp.add_argument("--log", default=os.environ.get("SOQINDEXER_LOG", "INFO"))
        if rpc:
            sp.add_argument("--rpc", default=os.environ.get("SOQ_RPC_URL", "http://127.0.0.1:33389/"))
            sp.add_argument("--rpc-user", default=os.environ.get("SOQ_RPC_USER", "soqurpc"))
            sp.add_argument("--rpc-password", default=os.environ.get("SOQ_RPC_PASSWORD", ""))

    r = sub.add_parser("run", help="follow the chain"); common(r)
    r.add_argument("--poll", type=int, default=2); r.add_argument("--batch", type=int, default=200)
    r.add_argument("--max-rollback", type=int, default=2000)
    m = sub.add_parser("mempool", help="mempool watcher"); common(m); m.add_argument("--poll", type=int, default=3)
    s = sub.add_parser("status", help="print indexed tip"); common(s, rpc=False)
    x = sub.add_parser("reindex", help="reset chain + protocol state"); common(x, rpc=False)
    b = sub.add_parser("rollback", help="roll back to a height"); common(b, rpc=False); b.add_argument("--to", type=int, required=True)
    i = sub.add_parser("inscriptions", help="list sat-layer inscriptions"); common(i, rpc=False)
    i.add_argument("--address"); i.add_argument("--id"); i.add_argument("--limit", type=int, default=50)
    i.add_argument("--json", action="store_true")
    one = sub.add_parser("inscription", help="show one inscription"); common(one, rpc=False)
    one.add_argument("inscription_id"); one.add_argument("--json", action="store_true")
    sat = sub.add_parser("sat", help="show the owner of a sat"); common(sat, rpc=False)
    sat.add_argument("sat", type=int); sat.add_argument("--json", action="store_true")
    sats = sub.add_parser("sats", help="show sat ranges of an output"); common(sats, rpc=False)
    sats.add_argument("txid"); sats.add_argument("--vout", type=int); sats.add_argument("--json", action="store_true")
    cols = sub.add_parser("collections", help="list Ordinals-style collections"); common(cols, rpc=False)
    cols.add_argument("--min-items", type=int, default=1); cols.add_argument("--limit", type=int, default=50)
    cols.add_argument("--offset", type=int, default=0); cols.add_argument("--json", action="store_true")
    col = sub.add_parser("collection", help="show a collection and its items"); common(col, rpc=False)
    col.add_argument("inscription_id"); col.add_argument("--json", action="store_true")
    tr = sub.add_parser("traits", help="show an inscription's Ordinals traits"); common(tr, rpc=False)
    tr.add_argument("inscription_id"); tr.add_argument("--json", action="store_true")
    return p


def _rows(rows):
    return [dict(r) for r in rows]


def _print_rows(rows, as_json, columns=None):
    rows = _rows(rows)
    if as_json:
        print(json.dumps(rows, indent=2, default=str))
        return
    if not rows:
        print("(none)")
        return
    keys = columns or list(rows[0].keys())
    for row in rows:
        print("  ".join("%s=%s" % (k, row.get(k)) for k in keys))


def _print_inscriptions(db, args):
    if args.id:
        rows = db.fetchall("SELECT * FROM inscriptions WHERE inscription_id=?", (args.id,))
    elif args.address:
        rows = db.fetchall("SELECT * FROM inscriptions WHERE address=? ORDER BY height DESC LIMIT ?",
                           (args.address, args.limit))
    else:
        rows = db.fetchall("SELECT * FROM inscriptions ORDER BY height DESC LIMIT ?", (args.limit,))
    _print_rows(rows, args.json, ["inscription_id", "sat", "address", "content_type", "content_len",
                                  "height", "txid", "vout"])
    return 0


def _print_inscription(db, args):
    row = db.fetchone("SELECT * FROM inscriptions WHERE inscription_id=?", (args.inscription_id,))
    if not row:
        print("inscription not found:", args.inscription_id)
        return 1
    _print_rows([row], args.json)
    return 0


def _print_sat(db, args):
    row = db.fetchone("SELECT * FROM sat_ranges WHERE start_sat<=? AND end_sat>? AND spent_by_txid IS NULL "
                      "ORDER BY height DESC LIMIT 1", (args.sat, args.sat))
    if not row:
        row = db.fetchone("SELECT * FROM sat_ranges WHERE start_sat<=? AND end_sat>? "
                          "ORDER BY height DESC LIMIT 1", (args.sat, args.sat))
    if not row:
        print("sat not found:", args.sat)
        return 1
    ins = db.fetchall("SELECT * FROM inscriptions WHERE sat=? ORDER BY height DESC", (args.sat,))
    if args.json:
        print(json.dumps({"sat": args.sat, "range": dict(row), "inscriptions": _rows(ins)},
                         indent=2, default=str))
    else:
        _print_rows([row], False, ["txid", "vout", "start_sat", "end_sat", "height",
                                   "spent_by_txid", "spent_height"])
        for i in ins:
            _print_rows([i], False, ["inscription_id", "address", "content_type", "content_len", "height"])
    return 0


def _print_sats(db, args):
    if args.vout is None:
        rows = db.fetchall("SELECT * FROM sat_ranges WHERE txid=? ORDER BY vout, seq", (args.txid,))
    else:
        rows = db.fetchall("SELECT * FROM sat_ranges WHERE txid=? AND vout=? ORDER BY seq",
                           (args.txid, args.vout))
    _print_rows(rows, args.json, ["txid", "vout", "seq", "start_sat", "end_sat", "height",
                                  "spent_by_txid", "spent_height"])
    return 0


def _print_collections(db, args):
    rows = list_collections(db, limit=args.limit, offset=args.offset, min_items=args.min_items)
    _print_rows(rows, args.json, ["collection_id", "child_count", "parent_address",
                                  "parent_content_type", "parent_content_len", "parent_height"])
    return 0


def _print_collection(db, args):
    parent, items = get_collection(db, args.inscription_id)
    if parent is None and not items:
        print("collection not found:", args.inscription_id)
        return 1
    if args.json:
        print(json.dumps({"collection": dict(parent) if parent else None,
                          "child_count": len(items), "items": _rows(items),
                          "ancestors": ancestors(db, args.inscription_id)}, indent=2, default=str))
        return 0
    if parent is not None:
        _print_rows([parent], False, ["inscription_id", "address", "content_type", "content_len", "height"])
    else:
        print("collection_id=%s (parent inscription not indexed)" % args.inscription_id)
    print("items:", len(items))
    _print_rows(items, False, ["inscription_id", "sat", "address", "content_type", "content_len", "height"])
    return 0


def _print_traits(db, args):
    rows = db.fetchall("SELECT name, value, value_type FROM traits WHERE inscription_id=? ORDER BY name",
                       (args.inscription_id,))
    if args.json:
        print(json.dumps({"inscription_id": args.inscription_id,
                          "traits": {r["name"]: r["value"] for r in rows}}, indent=2, default=str))
        return 0
    if not rows:
        print("(no traits)")
        return 0
    _print_rows(rows, False, ["name", "value", "value_type"])
    return 0


def _redact(url):
    """Hide credentials in a DSN for display: postgres://user:***@host/db."""
    import re
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", str(url))


def main(argv=None):
    args = _parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, str(args.log).upper(), logging.INFO),
                        format="%(asctime)s [%(name)s] %(levelname)s %(message)s", stream=sys.stdout)
    db = schema.ensure(Database.open(args.db))
    try:
        return _dispatch(args, db)
    finally:
        try:
            db.close()
        except Exception:
            pass


def _dispatch(args, db):
    if args.cmd == "status":
        print("db:", _redact(args.db))
        print("last_height:", get_meta(db, "last_height", "-1"), "last_hash:", get_meta(db, "last_hash", ""))
        print("chain_height:", get_meta(db, "chain_height", "?"), "node_synced:", get_meta(db, "node_synced", "?"))
        tok = db.fetchall("SELECT name, soqune_id, minted, cap FROM soqune_tokens ORDER BY soqune_id")
        for t in tok:
            print("token:", t["name"], t["soqune_id"], "minted %s/%s" % (t["minted"], t["cap"]))
        return 0
    if args.cmd == "reindex":
        chain.reset_chain(db); print("chain + protocol state reset; run `soqindexer run` to rebuild"); return 0
    if args.cmd == "rollback":
        utxo = chain.load_utxo(db)
        tip = chain.rollback_to(db, args.to, utxo)
        print("rolled back to", tip); return 0
    if args.cmd == "inscriptions":
        return _print_inscriptions(db, args)
    if args.cmd == "inscription":
        return _print_inscription(db, args)
    if args.cmd == "sat":
        return _print_sat(db, args)
    if args.cmd == "sats":
        return _print_sats(db, args)
    if args.cmd == "collections":
        return _print_collections(db, args)
    if args.cmd == "collection":
        return _print_collection(db, args)
    if args.cmd == "traits":
        return _print_traits(db, args)
    rpc = SoqRpc(args.rpc, args.rpc_user, args.rpc_password)
    stop = runner.Stop().install()
    if args.cmd == "mempool":
        mempool.run(db, rpc, poll=args.poll, stop=stop); return 0
    runner.run(db, rpc, poll=args.poll, batch=args.batch, stop=stop, max_rollback=args.max_rollback)
    return 0


if __name__ == "__main__":
    sys.exit(main())
