# Changelog

All notable changes to `soqindexer` are documented here.

## 0.2.0

### Published rules & protocol

- **`PROTOCOL.md`** — the published rules for the Soqunes token protocol, covering the six points
  requested by Soqucoin: message layout byte by byte, how units are created/moved/split, what a
  malformed message does, what a spend with no message does, the width of every integer, and how the
  indexer handles a replaced block.
- **64-bit integers.** Every wire integer is an unsigned 64-bit LEB128 varint (≤ 10 bytes, ≤ 2^64−1);
  a truncated/over-long varint or one that does not fit in 64 bits makes the message a cenotaph.
  README, `PROTOCOL.md` and the explorer docs now agree (README previously said 63 bits).
- **Default allocation (carry).** Any token UTXO a transaction spends is allocated to its target
  output (the `pointer` output, else the first address output) — including spends with **no** message
  and cenotaphs. Units are no longer left stranded on a spent outpoint. If there is no address output
  the units are burned.
- **`pointer`** indexes the **address-output list** (README/code); the explorer docs were corrected to
  match (it previously said "output index").
- **Additive mint/etch.** When a transaction both spends token units and creates units on the same
  output, the output holds `carried + minted` (mint/etch upserts are additive).
- **Docs.** `SoqNFT.md` is the single NFT specification (Ordinals-style: collection = parent
  inscription, item = child inscription).
- **v6 verification documented** (`SoqNFT.md` §4.6): the indexer enforces the content-vs-commitment
  hash check (nodes do not); and the v6 reveal script must be key-bound with
  `OP_CHECKDILITHIUMKEYHASH` — the `OP_DROP … OP_1` form returns true for anyone once v6 activates.

### Features

- **Ordinals-style sat / inscription tracking** — `sat_tracking` assigns FIFO sat ranges to every
  output, binds inscriptions from witness/OP_RETURN envelopes to a sat, and follows them through
  spends. New tables: `sat_ranges`, `inscriptions`, `inscription_transfers`, `inscription_undo`,
  `sat_meta`. Integrated into `process_block`, `rollback_block`, `rollback_to` and `reset_chain`.
- **`find_envelopes(tx)`** — carrier-agnostic envelope discovery in `vin[].txinwitness` and
  OP_RETURN outputs.
- **Ordinals-style collections** — a collection is a parent inscription and its items are the
  inscriptions that reference it via tag 3. Canonical Ordinals binary parent encoding
  (`encode_inscription_id` / `parse_inscription_id`), provenance enforcement (the parent's sat must
  be spent as an input), and `soqindexer/collections.py` queries (`list_collections`,
  `get_collection`, `children`, `ancestors`).
- **Traits (Ordinals properties, tag 17)** — dependency-free CBOR decoder (`soqindexer/cbor.py`),
  `inscriptions.encode_properties` / `properties_traits`, optional Brotli (tag 19), storage of
  `metadata`/`properties` on `inscriptions` and a queryable `traits` table (with rollback).
- **CLI** — `inscriptions`, `inscription`, `sat`, `sats`, `collections`, `collection` and `traits`
  queries for the sat/collection layer.

### Tests

- `tests/test_sat_tracking.py` covers coinbase range assignment, FIFO transfers, inscription
  binding/movement, reorg rollback, binary parent round-trips, collections, properties/traits and
  CLI queries.

## 0.1.0 — initial public release

### Features

- **`soqindexer` package** — `db` (SQLite / PostgreSQL), `schema`, `codec`, `rpc`
  (retries/backoff), `accounting`, `protocol`, `chain`, `mempool`, `runner`, `cli`.
- **Fork-point rollback** — per-block undo journal (`block_undo`) plus height-stamped protocol
  state (`soqune_utxos.height`, `soqune_applied.height`, `soqune_undo_utxos`); reorgs within
  `--max-rollback` (default 2000) never trigger a full reindex.
- **Consensus-grade ingestion** — parent-hash verification on every block; idempotent
  `process_block` (same height+hash is a no-op); UTXO cache snapshot/restore on failed blocks;
  chain rows and protocol state committed in one transaction.
- **Soqunes protocol** — `OP_RETURN OP_13` messages, commit/reveal etch, mint (tag `20`),
  pointer transfers, cenotaph handling (a malformed message never aborts a block); mint
  height window enforced.
- **Address fallback** — `addresses[]` → `address` → decode `5120<prog>` to bech32m (`sq`).
- **Mempool watcher** — separate process, fetches only new txids and refreshes fee/size.
- **CLI** — `run`, `mempool`, `status`, `rollback`, `reindex`; graceful SIGINT/SIGTERM;
  structured logging.
- **PostgreSQL backend** — `pip install soqindexer[postgres]` (same SQL, dialect handling).

### Known limitations

- No edicts; a token UTXO spent without a pointer message is not burned (it stays assigned
  until a pointer transfer moves it).
- Unresolved inputs (prevout unknown to the index) record `fee_sats=0` / `prev_address=NULL`.
- `addresses.balance_sats` is maintained incrementally (with undo), not derived per query.
- Token rules are intentionally partial and are subject to community agreement
  (see the research/experimental notice in `README.md`).
