# Soqunes protocol — published rules

> **Status: research & experimental — not audited, not for real value.**
> This document states the rules of the **Soqunes** token protocol so that an outside reader can
> check balances against a Soqucoin node. It is the companion to `README.md` and describes the
> behaviour of the reference indexer in `soqindexer/`.

**Source of truth.** The Soqucoin chain is the source of truth. Balances are credited from blocks
only; there is no off-chain ledger and no signed intent. The rules below are what
`soqindexer/protocol.py`, `soqindexer/codec.py` and `soqindexer/chain.py` implement.

**Scope.** Soqunes is a Runes-style token protocol carried in an `OP_RETURN OP_13` (`6a5d`)
message. This document covers the six points an outside reader needs
(the layout of a message; how units are created, moved and split; what a malformed message does;
what a spend with no message does; the width of every integer; how the indexer handles a replaced
block). A short mapping is in [§11](#11-the-six-required-points).

> **Credits.** The message design is inspired by the **Runes** protocol
> ([guide](https://docs.ordinals.com/runes), reference implementation
> [`ordinals/ord`](https://github.com/ordinals/ord), CC0-1.0). This is an **independent**
> implementation and is **not affiliated with or endorsed by** the Runes / `ord` authors. Soqunes
> differs from Runes where noted (no edicts; single data push; `pointer` indexes the address-output
> list; 64-bit integers).

---

## 1. Where a message lives

A transaction may carry **one** Soqunes message. The message lives in the **first** transaction
output whose script begins with the bytes `6a5d` (`OP_RETURN OP_13`). Outputs are searched in
output order; only the first match is read, later matches are ignored.

If no output script begins with `6a5d`, the transaction is **not** a Soqunes message and has no
protocol effect — not even a cenotaph (§8). A plain `OP_RETURN` text output (e.g. `SOQ1:…` or
`COMMIT:…`) is not a Soqunes message.

## 2. Byte layout

```
6a          OP_RETURN
5d          OP_13            protocol marker
<push>      one data push    the payload
```

The push is the **first** data push after `5d`. Only one push carries the payload; bytes that
follow the push are ignored (Soqunes does **not** concatenate several pushes, unlike Runes).

The push opcode depends on the payload length `L` (bytes):

| payload length `L` | push bytes | opcode |
|---|---|---|
| 0 – 75 | `L` | direct push |
| 76 – 255 | `4c L` | `OP_PUSHDATA1` |
| 256 – 65535 | `4d Llo Lhi` | `OP_PUSHDATA2` (little-endian length) |

Any other opcode — including `OP_PUSHDATA4` (`0x4e`) — means the output is **not** a Soqunes
message and is ignored. The length byte(s) declare the payload size; the decoder reads up to that
many bytes (a declared length larger than the remaining bytes reads only what is present).

## 3. Integers — width

The payload is a flat sequence of **unsigned LEB128 varints**. Every integer — every tag and every
value — is an **unsigned 64-bit integer**: at most 10 bytes and at most `2^64 − 1`
(`0xFFFFFFFFFFFFFFFF`).

* 7 bits per byte, least-significant group first; the high bit (`0x80`) marks continuation.
* A varint that is truncated, longer than 10 bytes, or whose value does not fit in 64 bits makes
  the message a **cenotaph** ([§8](#8-malformed-message-cenotaph)).

The integers are read as `(tag, value, tag, value, …)` pairs:

* Tag `0` (`body`) is a **standalone flag**: it consumes no value.
* If the same tag appears more than once, the **last** value wins.
* Unknown tags are ignored.
* A trailing tag with no following value makes the message a **cenotaph**.

## 4. Tags

| Tag | Field | Value |
|---|---|---|
| `0` | body flag | none (standalone) |
| `1` | divisibility | integer (reference encoder clamps to 0–38) |
| `2` | premine | units credited at etch time |
| `4` | name | base-26 `A`=1 … `Z`=26, big-endian |
| `5` | spacers | bitmask of gaps in the display name |
| `6` | symbol | one code point |
| `20` | mint | target `soqune_id` |
| `77` | amount | units minted per mint transaction |
| `78` | cap | maximum number of mints |
| `79` | height_start | mint window start (inclusive; `0` = open) |
| `80` | height_end | mint window end (inclusive; `0` = open) |
| `81` | offset_start | relative window start (`0` = open) |
| `82` | offset_end | relative window end (`0` = open) |
| `91` | pointer | index into the **address-output list** ([§5](#5-output-targeting-pointer)) |

Tags `100`–`109` are reserved for the SoqNFT extension (`SoqNFT.md`); a mint that carries them is a
SoqNFT item. They are not part of the token rules in this document.

A message is classified by its tags, in this order:

1. **mint** if tag `20` is present,
2. otherwise **etch** if any etch tag (`1`,`2`,`4`,`5`,`6`,`77`,`78`,`79`,`80`,`81`,`82`) is present,
3. otherwise **transfer** if tag `91` is present,
4. otherwise it has no effect.

## 5. Output targeting (pointer)

Every credit needs a destination output. The target list is built from the transaction's outputs
that **carry an address**, in output order:

```python
targets = [output for output in tx.outputs if output has an address]
```

* `pointer` (tag `91`) selects `targets[pointer]`.
* Out of range, or no pointer → `targets[0]` (the first address output).
* If the transaction has **no** address output → there is no target (see §6, §7, §8 for what each
  message does then).

`pointer` indexes the **address-output list**, not the raw vout. A transaction whose first output
is the `OP_RETURN` message therefore still has its first address output at `pointer = 0`.
(This is the one place where Soqunes keeps the address-output list; Runes indexes the raw outputs.)

## 6. Etch — units are created (premine)

An etch is a two-transaction **commit / reveal**. Copying a message from the mempool is useless:
only the holder of the commit output can reveal it.

**Commit (tx 1).** Pays a fresh address *and* carries a plain-text marker in the same transaction:

```
OP_RETURN  "COMMIT:<HASH256(message_script_bytes)>"
```

`HASH256` is **double SHA-256** of the raw message script bytes (`6a5d…`), not of the hex string.
The marker is `7 + 64 = 71` bytes and fits in one push.

**Reveal (tx 2 = the etch).** Spends the commit output and carries the message. It is valid only if
all three hold:

1. the reveal spends an output of a transaction that carries the matching `COMMIT:` marker,
2. that commit transaction is confirmed and at least **`COMMIT_DEPTH = 6`** blocks old, and
3. the message decodes and carries a non-empty name (tag `4`).

Otherwise it is a **cenotaph** — recorded as applied, no soqune created.

On success:

* `soqune_id = (height << 32) | tx_index`, where `tx_index` is the transaction's position inside
  the block.
* Names are unique and case-normalised to uppercase; **first valid etch wins**; later etches with
  the same name have no effect.
* `premine` units (tag `2`) are **credited to the pointer target** (§5) and a token UTXO row is
  created at that output. If there is no address output, no premine is credited.
* An `etch` event is written (`address` = the name, `units` = 0).

## 7. Mint — units are created

Tag `20` carries the target `soqune_id`. The minted quantity is the token's own `amount` field
(tag `77` of the etch); the mint message does not restate it.

Accepted when all hold:

* the token exists,
* its `amount > 0`,
* the height window allows it (`height_start ≤ h ≤ height_end`, `0` = open),
* `cap == 0` or `minted + 1 ≤ cap`,
* the pointer target resolves to an address.

Effects: `minted += 1`; `amount` units are **credited to the pointer target** and one token UTXO
row is created there; one `mint` event is written. **At most one mint per transaction.**

## 8. Transfer — units are moved, never split

There is **no transfer opcode and no edicts**. Any token UTXO a transaction spends is **allocated
to the transaction's target output** — §5: the pointer output if the message carries tag `91`, else
the first address output:

1. Each input's token UTXOs are looked up and summed per `soqune_id`. Every consumed UTXO is
   journaled into `soqune_undo_utxos` (so a rollback can restore it), then removed and the sender
   debited.
2. If the transaction has an address output, the summed units of each token are credited to the
   **single** target and a new token UTXO row is created there. One `transfer` event is written per
   token.
3. If the transaction has **no** address output, the consumed units are **not** re-credited: they
   are destroyed (burned).

This is the **default allocation**. It runs for every transaction that spends token UTXOs — whether
it carries no message (§10), a cenotaph (§9) or a transfer. The only difference is the target: a
transfer message can name it with `pointer`; otherwise it is the first address output. A transaction
that spends no token UTXO moves nothing.

Properties:

* **No split.** A token's units always move as one lump to one output. There is no way to send part
  of a token UTXO to one output and part to another (`SoqNFT` and `README` call this "no edicts").
* **Merge.** Token UTXOs of the same `soqune_id` spent in the same transaction are summed and land
  on one output.
* **Additive.** If a transaction both spends token units and creates units on the **same** output
  (a mint or etch whose target is also the allocation target), the output holds the carried units
  plus the created units: `units = carried + minted`.

## 9. Malformed message (cenotaph) — effect on input units

A **cenotaph** is a message that decodes but has no protocol effect. It is recorded in
`soqune_applied` (so it is never re-processed) and **never aborts a block**. A message is a
cenotaph when:

* the payload has a truncated varint, a varint longer than 10 bytes, or a value that does not fit
  in 64 bits (§3), or
* there is a trailing tag with no value.

**Effect on the units on the inputs.** A cenotaph still performs the default allocation (§8): the
input token UTXOs are consumed and their units move to the transaction's first address output (or
are burned if there is no address output). A cenotaph never creates, mints or etches anything.
(Soqunes differs from Runes here: a Runes cenotaph **burns** the input runes; a Soqunes cenotaph
**carries** them to the next output instead.)

The following are **not** cenotaphs; they decode but have no effect on the token state:

| Condition | Result |
|---|---|
| `mint` for an unknown `soqune_id` | no effect |
| mint outside its height window, or past its cap | no effect |
| `etch` without a non-empty name | no effect |
| `etch` with an already-etched name | no effect |
| `etch` whose commit marker is missing or too young | no effect |

`soqune_applied(txid)` is the idempotency guard: a txid is applied at most once; the row carries the
height so a rollback can clear it.

## 10. Spend with no message

A transaction that spends token UTXOs but carries **no** Soqunes message (no `6a5d` output) still
performs the default allocation (§8): the input token UTXOs are consumed and their units move to
the transaction's first address output (or are burned if it has no address output). This keeps
units with the coins when they are spent, instead of stranding them on a spent outpoint.

## 11. Replaced block (reorg)

The algorithm is `soqindexer/chain.py`.

**Detecting a replaced block.** Before indexing a block at height `h`, the indexer compares:

* the block's `previousblockhash` with the hash it stored for `h−1`, and
* its hash with the hash it already stored for `h` (if any).

A mismatch raises a reorg. Re-indexing the same `(height, hash)` is a no-op (idempotent).

**Recovery.** The indexer finds the highest indexed height the node still agrees with (the *fork
point*) and rolls back to it — chain state *and* protocol state — through a per-block undo journal,
without a full reindex. Reorgs deeper than `--max-rollback` (default **2000** blocks) fall back to
a full `reindex`.

**What is rolled back** (`rollback_protocol`), all keyed by height:

1. token UTXOs created above the fork are deleted and their balances debited;
2. token UTXOs consumed above the fork are restored from `soqune_undo_utxos` and re-credited;
3. `soqune_tokens.minted` is decremented by the mint events above the fork;
4. tokens etched above the fork are deleted, then their events and `soqune_applied` rows;
5. zero balances are dropped.

Application tables (orders, keys, wallets) are never touched by a chain rebuild.

**Undo data.** Keep the undo journal for at least the reorg depth you want to support (the
Soqucoin node itself refuses new headers on a branch forking 288 or more blocks down). Manual:
`soqindexer rollback --to <height>`, `soqindexer reindex`.

## 12. The six required points

| Required point | Section |
|---|---|
| the layout of a message, byte by byte | §2 (and §1) |
| how units are created, moved and split | §6, §7, §8 — created by etch premine and mint; moved whole by transfer; **never split** |
| what a malformed message does | §9 (cenotaph; input units are carried to the target — never left stranded) |
| what a spend with no message does | §10 (default allocation; input units are carried to the first address output) |
| the width of every integer | §3 (**unsigned 64-bit** LEB128) |
| how the indexer handles a replaced block | §11 |

## Sources

* `soqindexer/codec.py` — `leb128_encode/decode`, `soqunes_ints`, `soqunes_fields`, tag table.
* `soqindexer/protocol.py` — `parse`, `apply`, `_output_target`, `_allocate_inputs`, `_etch`, `_mint`,
  `_commit_valid`, `COMMIT_DEPTH`.
* `soqindexer/chain.py` — `process_block`, reorg detection, `rollback_to`, `rollback_block`.
* `tests/test_chain_deep.py`, `tests/test_protocol_messages.py` — the behaviours above.
