"""Ordinals-style collections.

A **collection** is a parent inscription; its **items** are the inscriptions that
reference it through the `parent` tag (tag 3). The parent relationship is only
recorded when the parent's sat is spent as an input of the item's transaction
(Ordinals provenance, enforced in `sat_tracking`), so `parent` is already trusted
by the time it lands in the `inscriptions` table.

A parent may itself be a child of another inscription, so collections nest. A
collection can be "closed" by burning its parent inscription (no more items can
be issued because the parent's sat can no longer be spent).

Pure SQL, no I/O.
"""


def child_count(db, parent_id):
    """Number of direct items in the collection."""
    r = db.fetchone("SELECT COUNT(*) AS n FROM inscriptions WHERE parent=?", (parent_id,))
    return int(r["n"]) if r else 0


def children(db, parent_id, limit=None, offset=0):
    """Direct items of the collection, oldest first."""
    sql = "SELECT * FROM inscriptions WHERE parent=? ORDER BY height, txid, vout"
    params = [parent_id]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
    return db.fetchall(sql, tuple(params))


def get_collection(db, parent_id):
    """Return `(parent_row_or_None, items)` for a collection id."""
    parent = db.fetchone("SELECT * FROM inscriptions WHERE inscription_id=?", (parent_id,))
    return parent, children(db, parent_id)


def list_collections(db, limit=50, offset=0, min_items=1):
    """Collections (parents with at least `min_items` items), busiest first.

    Each row: `collection_id`, `child_count` and the parent's own metadata
    (`parent_address`, `parent_content_type`, `parent_content_len`, `parent_height`)
    when the parent inscription is known.
    """
    return db.fetchall(
        "SELECT c.parent AS collection_id, COUNT(*) AS child_count, "
        "p.address AS parent_address, p.content_type AS parent_content_type, "
        "p.content_len AS parent_content_len, p.height AS parent_height "
        "FROM inscriptions c LEFT JOIN inscriptions p ON p.inscription_id = c.parent "
        "WHERE c.parent IS NOT NULL AND c.parent <> '' "
        "GROUP BY c.parent, p.address, p.content_type, p.content_len, p.height "
        "HAVING COUNT(*) >= ? "
        "ORDER BY child_count DESC, c.parent LIMIT ? OFFSET ?",
        (int(min_items), int(limit), int(offset)))


def ancestors(db, inscription_id, max_depth=64):
    """Walk `parent` links upward from an inscription to the collection root."""
    chain = []
    seen = set()
    current = db.fetchone("SELECT inscription_id, parent FROM inscriptions WHERE inscription_id=?",
                          (inscription_id,))
    while current and current["parent"] and current["parent"] not in seen and len(chain) < max_depth:
        seen.add(current["parent"])
        chain.append(current["parent"])
        current = db.fetchone("SELECT inscription_id, parent FROM inscriptions WHERE inscription_id=?",
                              (current["parent"],))
    return chain
