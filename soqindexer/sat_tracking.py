"""Sat-range tracking — Ordinals-style sat ownership for SoqNFT inscriptions.

Every output is backed by one or more **sat ranges** `[start, end)`. Ranges are
assigned FIFO ("first sat"): the sats of a transaction's inputs are distributed
to its outputs in output order. A coinbase transaction creates new sats; its
pool is `[counter, counter + value_out)`.

Sats are identified by a monotonic integer assigned in chain order. The counter
is derived from the chain itself (`MAX(end_sat)`), so it is deterministic and
reorg-safe: rolling back a block deletes its ranges and the counter shrinks
back automatically.

An **inscription** is bound to the sat at `pointer` of its transaction's sat
pool (default 0 = the first sat) and follows that sat through every spend. The
inscription's owner is the address of the output currently holding its sat.

Simplifications (documented in SoqNFT.md §3): fee sats are dropped rather than
reassigned to the coinbase; content is stored as hex text.

Pure SQL + Python, no I/O.
"""
from . import inscriptions

# Inscription table columns we keep in sync when a sat moves.
_INS_COLS = ("inscription_id, txid, vout, sat, address, content_type, content_len, content_hash, "
             "parent, metaprotocol, pointer, content, metadata, properties, properties_encoding, "
             "chunk_index, chunk_count, height, timestamp")


def _hex_or_none(value):
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return str(value)


def _trait_value(value):
    """(value_type, text) for a CBOR trait value."""
    if value is None:
        return "null", None
    if isinstance(value, bool):
        return "bool", "true" if value else "false"
    if isinstance(value, (int, float)):
        return "number", str(value)
    return "text", str(value)



def _counter(db):
    """Next free sat number = highest sat already assigned (0 on an empty chain)."""
    r = db.fetchone("SELECT MAX(end_sat) AS m FROM sat_ranges")
    return int(r["m"]) if r and r["m"] is not None else 0


def _ranges_of(db, txid, vout):
    """Sat ranges backing output (txid, vout), in order."""
    rows = db.fetchall("SELECT start_sat, end_sat FROM sat_ranges WHERE txid=? AND vout=? ORDER BY seq",
                       (txid, vout))
    return [(int(r["start_sat"]), int(r["end_sat"])) for r in rows]


def _store(db, txid, vout, ranges, height):
    for seq, (start, end) in enumerate(ranges):
        db.execute("INSERT INTO sat_ranges(txid,vout,seq,start_sat,end_sat,height) VALUES(?,?,?,?,?,?) "
                   "ON CONFLICT(txid,vout,seq) DO UPDATE SET start_sat=excluded.start_sat, "
                   "end_sat=excluded.end_sat, height=excluded.height",
                   (txid, vout, seq, start, end, height))


def _assign(pool, outputs):
    """Distribute `pool` (list of ranges) to `outputs` [(vout, value)] FIFO.

    Returns {vout: [ranges]} for outputs that received sats. Leftover sats (fees)
    are dropped.
    """
    remaining = list(pool)
    result = {}
    for vout, value in outputs:
        need = int(value)
        got = []
        while need > 0 and remaining:
            start, end = remaining[0]
            take = min(need, end - start)
            got.append((start, start + take))
            if take == end - start:
                remaining.pop(0)
            else:
                remaining[0] = (start + take, end)
            need -= take
        if got:
            result[vout] = got
    return result


def _sat_at(pool, pointer):
    """The sat at `pointer` offset into the sat pool, or None."""
    remaining = int(pointer or 0)
    for start, end in pool:
        size = end - start
        if remaining < size:
            return start + remaining
        remaining -= size
    return None


def _outputs(tx):
    """[(vout, value_sats)] for a verbose tx."""
    from . import codec
    return [(n, codec.parse_sats(o.get("value", 0))) for n, o in enumerate(tx.get("vout") or [])]


def _address_of(db, txid, vout):
    r = db.fetchone("SELECT address FROM tx_outputs WHERE txid=? AND vout=?", (txid, vout))
    return r["address"] if r else None


def _sat_in_pool(sat, pool):
    return any(start <= sat < end for start, end in pool)


def _parent_valid(db, parent_id, pool):
    """Ordinals provenance: the parent inscription's sat must be spent by this tx."""
    if not parent_id:
        return None
    r = db.fetchone("SELECT sat FROM inscriptions WHERE inscription_id=?", (parent_id,))
    if not r or r["sat"] is None:
        return None
    return parent_id if _sat_in_pool(int(r["sat"]), pool) else None


def _bind_inscriptions(db, tx, txid, height, timestamp, pool):
    """Record every inscription found in `tx`, bound to a sat from `pool`.

    Returns the number of inscriptions bound in this tx.
    """
    found = inscriptions.find_envelopes(tx)
    if not found:
        return 0
    bound = 0
    for index, env in found:
        pointer = env.get("pointer") or 0
        sat = _sat_at(pool, pointer)
        if sat is None:
            continue
        iid = inscriptions.inscription_id(txid, index)
        content = env.get("content") or b""
        content_hex = content.hex() if isinstance(content, (bytes, bytearray)) else str(content)
        digest = env.get("content_hash") or (inscriptions.sha256(content).hex() if content else None)
        parent = _parent_valid(db, env.get("parent"), pool)
        metadata_hex = _hex_or_none(env.get("metadata"))
        properties = env.get("properties")
        properties_hex = _hex_or_none(properties)
        properties_encoding = env.get("properties_encoding")
        db.execute(
            "INSERT INTO inscriptions(%s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(inscription_id) DO UPDATE SET address=excluded.address, "
            "content_type=excluded.content_type, content_len=excluded.content_len, "
            "content_hash=excluded.content_hash, content=excluded.content, parent=excluded.parent, "
            "metadata=excluded.metadata, properties=excluded.properties, "
            "properties_encoding=excluded.properties_encoding, chunk_index=excluded.chunk_index, "
            "chunk_count=excluded.chunk_count, "
            "spent_by_txid=NULL, spent_height=NULL" % _INS_COLS,
            (iid, txid, 0, sat, None, env.get("content_type"), len(content), digest,
             parent, env.get("metaprotocol"), pointer, content_hex, metadata_hex,
             properties_hex, properties_encoding, int(env.get("chunk_index") or 0),
             int(env.get("chunk_count") or 1), height, timestamp))
        db.execute("DELETE FROM traits WHERE inscription_id=?", (iid,))
        for name, value in inscriptions.properties_traits(properties, properties_encoding).items():
            vtype, text = _trait_value(value)
            db.execute("INSERT INTO traits(inscription_id,name,value,value_type,height) VALUES(?,?,?,?,?)",
                       (iid, name, text, vtype, height))
        # owner = address of the output whose sat range contains this sat
        for vout, _value in _outputs(tx):
            for start, end in _ranges_of(db, txid, vout):
                if start <= sat < end:
                    addr = _address_of(db, txid, vout)
                    db.execute("UPDATE inscriptions SET vout=?, address=? WHERE inscription_id=?",
                               (vout, addr, iid))
                    break
        bound += 1
    return bound


def _move_inscriptions(db, txid, height, timestamp):
    """Re-point inscriptions whose sat was spent by `txid` to their new output."""
    # inscriptions whose sat lies in a range now spent by this tx
    rows = db.fetchall(
        "SELECT i.inscription_id, i.sat, i.address, i.txid AS ins_txid, i.vout AS ins_vout "
        "FROM inscriptions i JOIN sat_ranges r ON r.spent_by_txid=? "
        "WHERE i.sat >= r.start_sat AND i.sat < r.end_sat AND i.spent_by_txid IS NULL "
        "AND i.txid <> ?",
        (txid, txid))
    for row in rows:
        iid = row["inscription_id"]
        sat = int(row["sat"])
        new_addr = new_vout = None
        for vout, _value in _outputs_by_txid(db, txid):
            for start, end in _ranges_of(db, txid, vout):
                if start <= sat < end:
                    new_addr = _address_of(db, txid, vout)
                    new_vout = vout
                    break
            if new_addr:
                break
        if not new_addr:
            continue
        existing = db.fetchone("SELECT 1 FROM inscription_undo WHERE height=? AND inscription_id=?",
                               (height, iid))
        if not existing:
            db.execute("INSERT INTO inscription_undo(height,inscription_id,prev_address,prev_txid,prev_vout,"
                       "prev_spent_by_txid,prev_spent_height) VALUES(?,?,?,?,?,?,?)",
                       (height, iid, row["address"], row["ins_txid"], row["ins_vout"], None, None))
        db.execute("UPDATE inscriptions SET vout=?, address=?, spent_by_txid=NULL, spent_height=NULL "
                   "WHERE inscription_id=?", (new_vout, new_addr, iid))
        db.execute("INSERT INTO inscription_transfers(inscription_id,txid,from_address,to_address,height,timestamp) "
                   "VALUES(?,?,?,?,?,?)", (iid, txid, row["address"], new_addr, height, timestamp))


def _outputs_by_txid(db, txid):
    rows = db.fetchall("SELECT vout, value_sats FROM tx_outputs WHERE txid=? ORDER BY vout", (txid,))
    return [(int(r["vout"]), int(r["value_sats"])) for r in rows]


def reassemble_content(db, content_hash, height=0):
    """Reassemble a chunked inscription's content, in `chunk_index` order.

    Chunks share `content_hash` and carry `chunk_index`/`chunk_count` (tag 9/10). When
    all chunks 0..count-1 are present the concatenation is verified against the hash
    and stored in `inscription_content`. Returns the full bytes, or None if incomplete
    or the SHA-256 does not match (cenotaph).
    """
    import hashlib
    rows = db.fetchall(
        "SELECT chunk_index, chunk_count, content_type, content FROM inscriptions "
        "WHERE content_hash=? ORDER BY chunk_index", (content_hash,))
    if not rows:
        return None
    count = max(int(r["chunk_count"] or 1) for r in rows)
    by_index = {int(r["chunk_index"] or 0): r for r in rows}
    if any(i not in by_index for i in range(count)):
        return None
    data = b"".join(bytes.fromhex(by_index[i]["content"] or "") for i in range(count))
    if hashlib.sha256(data).hexdigest() != content_hash:
        return None
    content_type = next((r["content_type"] for r in rows if r["content_type"]), None)
    db.execute(
        "INSERT INTO inscription_content(content_hash,content_type,size,chunk_count,content,complete,height) "
        "VALUES(?,?,?,?,?,1,?) ON CONFLICT(content_hash) DO UPDATE SET content_type=excluded.content_type, "
        "size=excluded.size, chunk_count=excluded.chunk_count, content=excluded.content, complete=1, "
        "height=excluded.height",
        (content_hash, content_type, len(data), count, data.hex(), height))
    return data


def content_by_hash(db, content_hash):
    """Reassembled content for a `content_hash`, or None if absent/incomplete."""
    r = db.fetchone("SELECT content_hash, content_type, size, chunk_count, content, complete "
                    "FROM inscription_content WHERE content_hash=?", (content_hash,))
    if not r or not r["complete"]:
        return None
    return {"content_hash": r["content_hash"], "content_type": r["content_type"],
            "size": int(r["size"] or 0), "chunk_count": int(r["chunk_count"] or 1),
            "content": bytes.fromhex(r["content"] or "")}



def mark_spent(db, txid, height):
    """Mark sat ranges consumed by `txid` as spent (called after inputs are known)."""
    db.execute("UPDATE sat_ranges SET spent_by_txid=?, spent_height=? WHERE spent_by_txid IS NULL "
               "AND (txid,vout) IN (SELECT prev_txid, vout FROM tx_inputs WHERE txid=?)",
               (txid, height, txid))


def apply_block(db, txs, height, timestamp=0):
    """Assign sat ranges for every tx in a block and bind/move inscriptions.

    `txs` is the verbose `getblock(hash, 2)` tx list. Caller owns the transaction.
    """
    counter = _counter(db)
    per_tx = {}          # txid -> (pool, assignment)

    # pass 1: non-coinbase transactions — sats come from their inputs
    for tx in txs:
        txid = tx["txid"]
        vin = tx.get("vin") or []
        if not vin or "coinbase" in vin[0]:
            continue
        pool = []
        for item in vin:
            pool.extend(_ranges_of(db, item.get("txid", ""), int(item.get("vout", 0))))
        assignment = _assign(pool, _outputs(tx))
        per_tx[txid] = (pool, assignment)
        for vout, ranges in assignment.items():
            _store(db, txid, vout, ranges, height)
        mark_spent(db, txid, height)

    # pass 2: coinbase — new sats start at the current counter
    for tx in txs:
        txid = tx["txid"]
        vin = tx.get("vin") or []
        if not (vin and "coinbase" in vin[0]):
            continue
        outputs = _outputs(tx)
        total = sum(v for _n, v in outputs)
        pool = [(counter, counter + total)] if total else []
        assignment = _assign(pool, outputs)
        per_tx[txid] = (pool, assignment)
        for vout, ranges in assignment.items():
            _store(db, txid, vout, ranges, height)

    # pass 3: inscriptions — bind new ones, move existing ones
    has_ins = bool(db.fetchone("SELECT 1 FROM inscriptions LIMIT 1"))
    for tx in txs:
        txid = tx["txid"]
        pool, _assignment = per_tx.get(txid, ([], {}))
        if _bind_inscriptions(db, tx, txid, height, timestamp, pool):
            has_ins = True
        if has_ins:
            _move_inscriptions(db, txid, height, timestamp)

    # pass 4: reassemble chunked content whose chunks are now complete (chunk_index order)
    for row in db.fetchall("SELECT DISTINCT content_hash FROM inscriptions "
                           "WHERE height=? AND content_hash IS NOT NULL", (height,)):
        reassemble_content(db, row["content_hash"], height)


def rollback(db, fork):
    """Undo sat ranges and inscription effects above `fork`. Caller owns the transaction."""
    for r in db.fetchall("SELECT inscription_id, prev_address, prev_txid, prev_vout FROM inscription_undo WHERE height>?", (fork,)):
        db.execute("UPDATE inscriptions SET vout=?, address=?, spent_by_txid=NULL, spent_height=NULL WHERE inscription_id=?",
                   (r["prev_vout"], r["prev_address"], r["inscription_id"]))
    db.execute("DELETE FROM inscription_undo WHERE height>?", (fork,))
    db.execute("DELETE FROM inscription_transfers WHERE height>?", (fork,))
    db.execute("DELETE FROM traits WHERE height>?", (fork,))
    db.execute("DELETE FROM inscriptions WHERE height>?", (fork,))
    db.execute("DELETE FROM sat_ranges WHERE height>?", (fork,))
    db.execute("UPDATE sat_ranges SET spent_by_txid=NULL, spent_height=NULL WHERE spent_height>?", (fork,))
