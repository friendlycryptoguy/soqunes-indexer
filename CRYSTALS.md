# Crystals — quantum-resistant NFTs on Soqucoin

> **Status: DRAFT / design proposal — not implemented.** Research & experimental.
> Ownership is secured by **post-quantum (quantum-resistant) ML-DSA-44** signatures, like every
> Soqucoin address. Inspired by **Ordinals**, but ownership is **token-based** (see below).

Crystals are on-chain NFTs: a **collection** is an etch, an **item** is a mint of that etch
carrying **on-chain content**. Owning a Crystal means holding a 1-of-1 token unit at a
quantum-resistant address — so a Crystal shows up in your wallet like any other asset and is
sent with a normal transfer.

---

## 0. TL;DR / design choices

| Question | Choice |
|---|---|
| Ownership model | **Token-based (1-of-1)** — *not* sat/outpoint tracking |
| Content | **On-chain** (in the mint transaction) |
| Collection | **Etch** (reuses the Soqunes token etch) |
| Item | **Mint** (`amount = 1`) of the collection token + content |
| PQ-safety | Free — all ownership keys are ML-DSA-44 |
| New indexer tables | **None** — reuse `soqune_tokens` (collections) + `soqune_events` (items) + a content column |

### Why token-based (option A) and not sat-tracked (option B, Ordinals-style)
- **A (chosen):** the NFT is a token unit in a token UTXO. Ownership/transfer reuse the existing,
  reorg-safe Soqunes machinery (`soqune_utxos`, `pointer` transfers, undo journal). Quantum-safe
  automatically. Minimal new code, low risk.
- **B (deferred):** the NFT is anchored to a specific satoshi and tracked through every spend
  ("first sat" FIFO). Faithful to Ordinals and gives sat-rarity/provenance, but needs a whole new
  reorg-safe sat-tracking state machine and content chunking. Not worth it for v1.

The only difference visible to users: **in both cases the NFT lives in the owner's wallet** and is
sent like a normal asset. A just avoids the sat bookkeeping.

---

## 1. Ownership model

- A **Crystal** = one indivisible unit of a collection token, held in a **token UTXO** at the
  owner's address (`soqune_utxos`).
- Ownership = controlling that UTXO → spendable only with the owner's **ML-DSA-44** key.
- A Crystal is **not** tied to a specific satoshi; its identity is the **content + the mint it came
  from** (see §3).

## 2. Collection = Etch

A collection is created with a normal **etch** (existing protocol). Fields:

| Etch field | Value | Meaning |
|---|---|---|
| `name` / `symbol` | e.g. `DEMOCATS` / `DC` | **collection name** (unique, base-26, first etch wins) |
| `amount` (`mint_units`) | **1** | one item per mint |
| `divisibility` | **0** | indivisible |
| `cap` | **N** | maximum items in the collection |
| `height_start` / `height_end` | window | mint window (optional) |
| `soqune_id` | `(height << 32) \| tx` | becomes the **collection id** |

The etch may carry **collection metadata** (cover, description) as on-chain content (§4).

## 3. Item = Mint + content

Each item is a **mint** of the collection token (`tag 20 = soqune_id`), `amount = 1`.

- **Item index** = the mint's order within the collection (1..cap).
- **Item name** = `<COLLECTION> #<index>` (label optional on-chain, §4).
- The mint transaction carries the **item content** on-chain (§4).
- The indexer already records the mint in `soqune_events(kind='mint', soqune_id=…)`; we add the
  content + label.

## 4. On-chain content

The runestone (`OP_RETURN OP_13`) carries **metadata** as tag/value integers; the **raw content
bytes** ride in **separate data outputs** of the same transaction (read by the indexer).

Proposed **content tags** (integers, added to the mint message):

| Tag | Field | Notes |
|---|---|---|
| `100` | `content_type` | small enum (0 text, 1 json, 2 svg, 3 png, 4 gif, 5 html, …) |
| `101` | `content_len` | content byte length (per chunk) |
| `102` | `chunk_index` | 0-based |
| `103` | `chunk_count` | total chunks |
| `104` | `content_hash0..3` | SHA-256 as 4× 64-bit integers (LEN128 is 63-bit capped) — optional; else recompute from content |
| `105` | `label` | optional item label (base-26 integer) |

**Carrier:** the raw content bytes are pushed in one or more additional outputs of the mint tx
(`OP_RETURN <push>`), oldest first. Chunk = one data output. The indexer concatenates the
`chunk_count` data outputs (ordered by vout) and optionally verifies `content_hash`.

> Open question: OP_RETURN standard size (~80 B) vs a witness-envelope carrier for larger
> artifacts. For small artifacts (SVG / JSON metadata) OP_RETURN chunks are enough.

## 5. Lifecycle

1. **Create collection** — `etch DEMOCATS {amount:1, cap:100, div:0}` (+ collection metadata).
2. **Mint item** — `mint` (1 unit) to the recipient output + on-chain content + optional label.
   - Enforced: `cap` not exceeded; window respected; exactly one item per mint tx (existing rules).
3. **Transfer** — a normal Soqunes **transfer** (spend the token UTXO + `pointer`); the Crystal
   (content stays with the unit) moves to the new owner.
4. **Sweep** — unchanged (token leftover → treasury).
5. **Settle complete** — a collection is "minted out" when `minted == cap`.

## 6. Indexer changes

**No new tables.** Extend the existing protocol state:

- `soqune_tokens` → the **collection** (already there: `name`, `cap`, `amount=1`, `divisibility=0`).
- `soqune_events` (kind `mint`) → the **items**. Add: `content_type`, `content_hash`,
  `content_len`, `label`, `item_index`.
- **Content bytes** (on-chain): store reassembled content in a new table `crystal_content`
  (`soqune_id`, `txid`, `content_type`, `bytes`/`sha256`, `size`) **or** re-read on demand from
  the indexed `tx_outputs.script_hex` of the data outputs (no extra storage). *(lean toward
  re-read-on-demand → zero storage.)*
- `protocol.apply` gains a `crystal`/`inscribe` path that: validates the mint, reads/verifies the
  content outputs, records the item meta. Reorg-safe via the existing undo journal (all writes are
  height-stamped).
- Ownership/transfer: **unchanged** (`soqune_utxos` / `soqune_balances`).

## 7. Transfer & ownership

- Transfer = spend the token UTXO with a `pointer` (existing path). No per-sat tracking.
- A Crystal is indivisible (`divisibility = 0`); sending "half a Crystal" is impossible.
- Wallet view: a Crystal appears as an asset line (collection name + `#index` + content preview);
  Sending = a normal send.

## 8. Rollback

Unchanged model: chain rows and protocol state commit per block; `rollback_protocol(fork)` clears
`soqune_events` / token UTXOs / balances above the fork. A Crystal item disappears on reorg like
any other protocol event.

## 9. CLI / API (proposed)

```
soqindexer crystals                      # list collections (etches with amount=1, div=0)
soqindexer crystals <collection>         # items + owners
soqindexer crystal  <txid>               # one item (meta + content)
```
API: `GET /crystals`, `GET /crystal/{txid}`, `GET /crystal/{txid}/content`.

## 10. Naming

```
Asset class : Crystal          (headline: Crystals — quantum-resistant NFTs)
Collection  : <NAME>           e.g. DEMOCATS   (on-chain etch name)
Item        : <NAME> #<index>  e.g. DEMOCATS #7
```

## 11. Open questions

1. Content carrier: OP_RETURN chunks vs a witness envelope (size / cost / standardness).
2. `content_hash` encoding (4× 64-bit tags) — or rely on recompute-from-content.
3. `content_type` enum set (MIME vs small enum).
4. Duplicate-content policy (allow identical SVGs across items?).
5. Whether a collection may be closed/extended (`cap` fixed at etch time).
6. Royalties / creator split — **out of scope** for v1 (no enforced marketplace).

## 12. Non-goals (v1)

- No sat/ordinal tracking, no parent/child inscriptions, no sat rarity (that is option B).
- No enforced royalties, no marketplace contract.
- No off-chain content hosting requirement (content is on-chain).
