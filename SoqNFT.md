# SoqNFT — quantum-resistant NFTs on Soqucoin

> **Status: IMPLEMENTED (soqindexer 0.2.0).** This document is **the NFT spec**. The layer shipped
> as an **Ordinals-style** model: a **collection is a parent inscription**, an **item is a child
> inscription** that references it via the `parent` tag (`3`, provenance-enforced), and an item is
> also a **Soqunes mint** unit. Content is committed on-chain (SHA-256 + type + length) and carried
> by a **pluggable carrier** (reference / OP_RETURN / witness v6 / witness v12–16). Ownership is
> secured by **post-quantum (quantum-resistant) ML-DSA-44** signatures, like every Soqucoin address.
> The token rules are in [`PROTOCOL.md`](PROTOCOL.md).
>
> **Shipped now (0.2.0):** inscriptions + sat/inscription tracking (`sat_tracking`), collections
> (parent/child provenance), traits (CBOR properties), content reassembly + SHA-256 verification,
> and the **SoqNFT Lane** miner for larger payloads.
> **Roadmap:** v6 P2WSH-Dilithium activation (BIP9) as the standard script-committed carrier,
> larger single-transaction payloads, and more carriers.
>
> **Verified 2026-11-17 against the live mainnet node** (`Soqucoin Core 2.6.1`, height 51,245,
> difficulty ≈ 9.5M, network ≈ 720 TH/s, 8 peers, 60 s blocks):
> - Mining RPCs are **disabled by default on mainnet**; restart with `-enablemining=1` to serve
>   `getblocktemplate`/`generate`/`generatetoaddress`/`createauxblock`/`getauxblock`/`submitauxblock`.
>   `submitblock` works without the flag (it only decodes the hex).
> - `-acceptnonstdtxn` is **not available on mainnet** (`init.cpp:1101`); the lane cannot simply
>   disable standardness.
> - The chain is **AuxPoW** (chain id `0x5351`); the tip is a merge-mined block whose parent
>   coinbase is from f2pool. `fAllowLegacyBlocks = true`, so **legacy Scrypt blocks are valid** and
>   AuxPoW is optional — no parent-chain merge-mining is mandatory.
> - `CheckTransaction` has **no output-script size limit** (only tx base size ≤ 1,000,000 B), so a
>   200 kB image is **consensus-valid** in one tx. It needs the lane only because of **relay/mempool
>   policy** and because **PoW is mandatory** — the lane is a sequencer, not a policy-only trick.
> - The lane therefore needs **real hashpower**. See §5.2 for the precise A/B runbooks.

SoqNFTs are on-chain NFTs: a **collection** is an etch, an **item** is a mint of that etch
carrying **content**. Owning a SoqNFT means holding a 1-of-1 token unit at a quantum-resistant
address — so a SoqNFT shows up in your wallet like any other asset and is sent with a normal
transfer.

The key design change in this revision: **the mint message always commits to the content**
(SHA-256 + type + length), and the raw bytes ride in a **carrier** that can change over time
without changing the protocol. A dedicated miner makes large carriers possible today; a BIP9
soft-fork (v6) makes them standard later. The indexer reads all carriers uniformly.

---

## 0. TL;DR / design choices

| Question | Choice |
|---|---|
| Ownership model | **Ordinals-style inscription** (collection = parent, item = child) + a **Soqunes mint** unit; sat/inscription provenance in the indexer |
| Collection | **Parent inscription**; items reference it via the `parent` tag (`3`) |
| Item | **Child inscription** (`parent` tag `3`) + a **Soqunes mint** (`amount = 1`) |
| Content commitment | **Always in the mint message** — SHA-256 + type + length |
| Content carrier | **Pluggable** — reference / OP_RETURN / witness v6 / witness v12–v16 |
| Larger payloads today | **SoqNFT Lane** — **Path B** external block builder (chosen); Path A relaxed-policy node as alternative |
| Lane path (chosen) | **B** = external block builder + `submitblock` (no policy patch, still needs PoW) |
| Batching | **B batches N mints per block** — one PoW amortized over many items; ~4–5 × 200 kB OP_RETURN mints, or ~19 × 200 kB v6-witness mints per block |
| Hashpower | **Required** — PoW/AuxPoW is consensus. Rent Scrypt hashpower or merge-mine; there is no policy-only path. Legacy Scrypt blocks are allowed (`fAllowLegacyBlocks = true`), so AuxPoW is optional. |
| Mining RPC | **Off by default on mainnet** — restart with `-enablemining=1` to serve `getblocktemplate`; `submitblock` works without it |
| 200 kB single tx | **Consensus: yes.** Policy: a single OP_RETURN is ~199.9 kB max without patching (`MAX_STANDARD_TX_WEIGHT = 800,000`); 200 kB+ needs a patch or the v6 witness carrier |
| Future-proof end-state | **v6 P2WSH-Dilithium activated** (BIP9) — standard, script-committed |
| New indexer tables | **Yes** — `inscriptions`, `sat_ranges`, `sat_meta`, `inscription_content`, `inscription_transfers`, `inscription_undo`, `traits` |
| Consensus change | **None** for v1/v1.5; **soft fork** only for v2 (v6) |

### Token-based ownership + sat-tracked provenance (option A + option B)
- **A (ownership):** the NFT is a token unit in a token UTXO. Ownership/transfer reuse the existing,
  reorg-safe Soqunes machinery (`soqune_utxos`, `pointer` transfers, undo journal). Quantum-safe
  automatically. Minimal protocol risk.
- **B (provenance, implemented):** every output is also backed by FIFO sat ranges ("first sat").
  Inscriptions bind to a sat and follow it through every spend. This gives sat-rarity, provenance
  and Ordinals-compatible inscription ids without changing the token protocol.
- The indexer tracks both layers in the same per-block transaction. A token transfer and a sat
  movement are rolled back together on a reorg.

The user-visible ownership model is unchanged: **the NFT lives in the owner's wallet** and is sent
like a normal asset. Option B adds provenance; it does not replace the token state machine.

---

## 1. Ownership model

- A **SoqNFT** is a **child inscription** bound to a sat, held in an output at the owner's address.
  Its identity is the **inscription id** (`<txid>i<vout>`); the collection is its **parent**.
- Ownership = controlling that output → spendable only with the owner's **ML-DSA-44** key.
- An item is also a **Soqunes mint** (`tag 20 = soqune_id`), so it reuses the reorg-safe token
  machinery (`soqune_utxos`, `pointer` transfers, undo journal).
- The indexer records an **Ordinals-style sat anchor**: the inscription is bound to the sat at its
  `pointer` and follows that sat through every spend (`sat_ranges`, `inscription_transfers`). The
  sat anchor is the primary provenance; the token mint is the wallet-facing unit.

## 2. Collection = parent inscription

A collection is a **parent inscription** (it carries the collection metadata/content). Its **items**
are the inscriptions that reference it via the `parent` tag (`3`).

- `collection_id` = the parent's **inscription id** (`<txid>i<vout>`).
- Provenance is enforced (§7.6/§7.7): `parent` is only recorded when the parent's sat is spent as an
  input of the item's transaction, so a copied `parent` tag is ignored.
- A parent may itself be a child, so collections **nest** (`collections.ancestors`).
- A collection is **closed** by burning its parent inscription (no more items can be issued).

> Earlier revisions described the collection as a Soqunes **etch**; the shipped model is the
> parent-inscription form above. An optional collection token, if used, is a separate Soqunes etch.

## 3. Item = child inscription (+ mint)

Each item is a **child inscription** that references the collection via the `parent` tag (`3`) and
carries the content commitment. It is also (optionally) a **Soqunes mint** (`tag 20 = soqune_id`).

- **Item identity** = its **inscription id**; **name** = `<COLLECTION> #<index>` (label optional, §4).
- The item transaction spends the parent's sat as an input (provenance), so an item is complete once
  mined — there is no separate reveal that could be censored or never mined.
- The indexer records the child in `inscriptions` (with `parent`, content + sat anchor) and, when
  present, the mint in `soqune_events(kind='mint', …)`.

---

## 4. Content carrier architecture (the rework)

### 4.1 The problem

The original draft put the raw content in "separate data outputs" of the mint tx. That runs into
Soqucoin's standardness rules:

- **OP_RETURN** is limited to **83 B script / ~80 B payload** and **one OP_RETURN per tx**
  (`multi-op-return`).
- The **witness v6** carrier is **usable today**, but non-standard: before activation it is
  **anyone-can-spend** (`interpreter.cpp`: `is_p2wsh_dilithium` + flag off → `set_success`), so only
  the SoqNFT Lane can mine the v6 output. It becomes **standard and script-enforced** on BIP9
  activation — the *same* carrier, no flow change.
- **v12–v16** are anyone-can-spend and work today, but are explicitly "until soft fork" — a window
  that will close, and their post-fork semantics are undefined.

So a single hard-coded carrier is either too small or has an expiry date. The fix is to make the
carrier **pluggable** and keep the commitment stable.

### 4.2 The commitment (always in the mint message)

The mint message is a normal `OP_RETURN OP_13` (`6a5d`) Soqunes message with the mint tag plus
SoqNFT commitment tags:

| Tag | Field | Notes |
|---|---|---|
| `100` | `content_type` | small enum (0 text, 1 json, 2 svg, 3 png, 4 gif, 5 html, …) |
| `101` | `content_len` | total content byte length |
| `102` | `content_hash0` | SHA-256, low 64 bits |
| `103` | `content_hash1` | SHA-256, bits 64–127 |
| `104` | `content_hash2` | SHA-256, bits 128–191 |
| `105` | `content_hash3` | SHA-256, high 64 bits |
| `106` | `carrier` | 0 reference, 1 op_return, 2 witness_v6, 3 witness_v12_16 |
| `107` | `chunk_count` | total chunks (default 1) |
| `108` | `chunk_index` | 0-based (default 0; for split carriers) |
| `109` | `label` | optional item label (base-26 integer) |

The SHA-256 is split into four 64-bit words; each encodes in at most 10 LEB128 bytes (the wire
decoder's limit). The commitment fits in one 80 B OP_RETURN: `mint` (~8 B) + type/len/carrier/chunks
(~12 B) + hash (~44 B) + optional label (~11 B) ≈ **63–65 B without label, 67–76 B with** (measured
from `soqnft_encode_mint`). The script is `6a5d` + push + payload ≈ **63–76 B**, inside the 83 B
limit. That is the **standard, always-available** path.

### 4.3 The carriers

| Carrier | `carrier` | Standard today? | Payload per tx | Future-proof? |
|---|---|---|---|---|
| **Reference** (hash only) | `0` | **yes** | ~0 B (content off-chain, keyed by hash) | **yes** |
| **OP_RETURN** (SoqNFT Lane) | `1` | no (relaxed policy) | ≤ ~199.9 kB without a patch; ~1 MB/block with a patched weight limit | bridge |
| **Witness v6** (P2WSH-Dilithium) | `2` | no today / **standard after activation** | kB–MB/block | **yes** (becomes standard) |
| **Witness v12–v16** (future-witness) | `3` | no (anyone-can-spend) | ~MB/block | **no** (window closes) |

- **Reference (0):** the mint message carries only the hash/type/length. The bytes live in the
  indexer's content store (or IPFS/Arweave), keyed by the SHA-256. The indexer serves
  `/soqnft/{hash}/content`. This is the normal NFT "content-by-reference" model and works with
  today's standardness. It is also the **fallback** when no larger carrier is available.
- **OP_RETURN (1):** the raw bytes are pushed in additional `OP_RETURN` outputs of the same tx.
  The SoqNFT Lane's relaxed policy allows multiple OP_RETURNs and a large `-datacarriersize`.
  Consensus has no 83 B limit and no per-output script-size limit for unexecuted scripts; the real
  limits are tx weight (`MAX_STANDARD_TX_WEIGHT = 800,000 WU` policy) and block base size
  (`MAX_BLOCK_BASE_SIZE = 1,000,000 B`). OP_RETURN bytes count **4 WU/B**, so a 200 kB payload is
  ~800k WU (≈20 % of a 4M WU block) and a ~1 MB payload fills a block. This is the **bridge** for
  larger payloads today.
  - **200 kB edge case (verified against `policy.cpp`):** `IsStandardTx` rejects when
    `GetTransactionWeight(tx) >= 800,000` (`reason = "tx-size"`). A 200,000-byte payload in a single
    OP_RETURN is already 800,000 WU *before* script framing (OP_RETURN + PUSHDATA4 ≈ 6 B) and tx
    overhead (version, Dilithium input/signature, value, locktime). So **exactly 200 kB does not fit
    the standard path**; the practical single-output ceiling is ≈ **199,900 B**. Three options:
    (a) trim/compress to ≤ ~199,900 B (no patch, one OP_RETURN, one tx);
    (b) patch `MAX_STANDARD_TX_WEIGHT` (A2 below);
    (c) use the v6 witness carrier, whose bytes cost **1 WU/B** — a 200 kB payload is only
    ~200k WU and fits comfortably, but v6 is non-standard until activation (lane only).
  - **Multi-output:** more than one OP_RETURN is rejected unconditionally by `IsStandardTx`
    (`nDataOut > 1` → `reason = "multi-op-return"`), independent of `-datacarriersize`. Splitting
    across multiple OP_RETURNs therefore requires the patched node (A2) or the external builder (B).
- **Witness v6 (2):** the raw bytes are in the witness stack of a v6 input. Witness bytes count
  **1 WU/B** (~4× cheaper than OP_RETURN). Same carrier, two states:
  - **Before activation (today):** the interpreter returns success without executing the script
    (`is_p2wsh_dilithium` + flag off → anyone-can-spend), so the v6 output is **non-standard** and
    only the SoqNFT Lane (custom block builder) can mine it. Do the **commit (v6 output) + reveal
    (spend carrying the content in the witness) in the same block** so it cannot be front-run.
  - **After activation:** the witnessScript is executed and committed by the 32-byte program; the
    carrier is **standard** (any miner). Policy limits apply: items ≤ **80 B**
    (`MAX_STANDARD_V6_ITEM_SIZE`), ≤ **100 items** per input, script ≤ **3600 B**.
  **Build the wallet to the post-activation rules from day one** — real witnessScript hash, ≤80 B
  items, a valid Dilithium signature — so **nothing changes when v6 activates**; only the need for
  the lane disappears. This is the **future-proof end-state, usable today**.
- **Witness v12–v16 (3):** the interpreter returns success without executing a script
  (`interpreter.cpp`: `is_future_witness → set_success`). Witness bytes count 1 WU/B and there is no
  script-level item limit. This is the **most efficient bridge today**, but it is explicitly
  "until soft fork" — do not build a protocol on it.

### 4.4 Carrier selection

The commitment already consumes most of the 83 B OP_RETURN budget (~63–76 B), and the mint tx may
carry **only one** standard OP_RETURN. So the selection is:

1. **Commitment only, no raw bytes:** reference (0). **Standard** — the mint tx has a single
   OP_RETURN. This is the only on-chain-bytes-free path and the always-available fallback.
2. **Raw bytes (any size), SoqNFT Lane available:** carrier 2 (v6 witness) is preferred for large
   payloads — 200 kB costs ~200k WU (1 WU/B) plus ~3,900 WU per input, comfortably under the 800k
   WU ceiling. carrier 1 (OP_RETURN) is simpler but costs 4 WU/B and hits the ~199.9 kB ceiling
   fast; carrier 3 (v12–v16 witness) is the cheapest bridge but expires. These carriers make the
   tx **non-standard** pre-activation and only the lane can mine it.
3. **Raw bytes, v6 active:** carrier 2 (v6 witness). Preferred once available: the mint tx keeps a
   single OP_RETURN and adds one standard v6 output, so the tx is **standard** again.
4. **Raw bytes, no lane, v6 not active:** fall back to reference (0) with an off-chain content
   store. A SoqNFT is never blocked — only its on-chain bytes are.

There is **no standard on-chain raw-content path before v6**. The SoqNFT Lane is the bridge; v6 is
the future-proof standard. The `carrier` tag tells the indexer where to look.

### 4.5 Content types (`content_type`, tag 100)

On-chain this is a **small integer** (compact, 1 LEB128 byte for the common cases). Off-chain the
indexer maps it **deterministically to a MIME type** — so wallets/servers never guess. Unknown ids
fall back to `application/octet-stream`. Ranges are reserved so the enum can grow without collisions:

| id | name | MIME |
|---|---|---|
| `0` | text | `text/plain; charset=utf-8` |
| `1` | json | `application/json` |
| `2` | svg | `image/svg+xml` |
| `3` | png | `image/png` |
| `4` | gif | `image/gif` |
| `5` | html | `text/html; charset=utf-8` |
| `6` | jpeg | `image/jpeg` |
| `7` | webp | `image/webp` |
| `8` | avif | `image/avif` |
| `9` | pdf | `application/pdf` |
| `10` | mp3 | `audio/mpeg` |
| `11` | ogg | `audio/ogg` |
| `12` | mp4 | `video/mp4` |
| `13` | webm | `video/webm` |
| `14` | glb | `model/gltf-binary` |
| `15` | markdown | `text/markdown; charset=utf-8` |
| `16` | binary | `application/octet-stream` |

- **0–31** standard media types · **32–63** reserved (future standard) · **64–127**
  application/experimental · **≥128** reserved. Only the table above is defined for v1; new ids are
  additive (old indexers already fall back to `application/octet-stream`).
- Implemented in `codec.CONTENT_TYPE` / `CONTENT_TYPE_MIME` with `content_type_id(name)` and
  `content_type_mime(id)`; the wallet sets the id, the indexer serves the MIME.

---

### 4.6 Verification and key binding (witness v6)

Two checks the Soqucoin **node does not** perform for witness v6, which the design must handle:

1. **Content vs. commitment.** The node does not check a revealed v6 `witnessScript` (or the carrier
   bytes) against the commitment the transaction carries — and, before activation, it does not
   execute the script at all. The **indexer must**, and does: every inscription is reassembled from
   its chunks in `chunk_index` order and hashed; when `sha256(data) != content_hash` the item is a
   **cenotaph** (no content stored). See `sat_tracking.reassemble_content` (pass 4 of `apply_block`),
   driven by the commitment tags `102`–`105` (§4.2). This is the rule an outside reader can check.
2. **Relay.** Before activation a v6 spend is **anyone-can-spend** at the consensus layer
   (`interpreter.cpp`: `is_p2wsh_dilithium` with `SCRIPT_VERIFY_P2WSH_DILITHIUM` off → `set_success`)
   and nodes do **not relay** it — only a miner running the changed policy (the SoqNFT Lane) includes
   it. The commit and the reveal must therefore go in the **same block**.

**Key binding (front-running).** The reference reveal script is

```
witnessScript = OP_DROP <envelope> OP_1        (build_inscriptions.witness_script)
```

`OP_DROP` discards the satisfaction signature **without checking it**, so nothing in the script ties
the spend to the owner's key:

- **Before activation** this is harmless in practice: the script is not executed (anyone-can-spend),
  and only the lane includes the spend, doing commit + reveal in one block.
- **After activation** the script *is* executed, and `OP_DROP <envelope> OP_1` still evaluates to
  true for **anyone**. An observer who sees a reveal could spend the v6 output first. The current
  script therefore does **not** satisfy the post-activation rules; "nothing changes when v6
  activates" holds only once the reveal script is key-bound.

**Key-bound reveal script (shipped).** The reference builder (`build_inscriptions.witness_script`)
now commits to the key with `OP_CHECKDILITHIUMKEYHASH` (`0xb6`, gated by
`SCRIPT_VERIFY_DILITHIUM_KEYHASH`):

```
<envelope> <keyhash> OP_CHECKDILITHIUMKEYHASH OP_1        keyhash = SHA256(pubkey)
```

which verifies `SHA256(pubkey) == keyhash` **and** the Dilithium signature, then leaves the single
truthy element the clean-stack rule requires. At spend time the witness provides the pubkey as a
satisfaction item: `[sig, pubkey, witnessScript, pubkey]` (the trailing item is the v6 pubkey). This
is the post-activation-safe form; the earlier `OP_DROP … OP_1` form is retired. Pre-activation it
makes no difference (the script is not executed); post-activation it is what prevents front-running.

**Existing inscriptions are unaffected.** Those built with the old form were revealed together with
their commit by the lane (commit + reveal in one block), and every v6 output is already spent — no
output is exposed. The builder change applies only to future builds.

## 5. The SoqNFT Lane (own miner for larger payloads) — shipped/used

### 5.1 Why an own miner

A block is validated by **consensus**, not policy. `CheckBlock`/`CheckTransaction` run without
`fRequireStandard`; `IsStandardTx` is only on the mempool path. A block containing a non-standard
large OP_RETURN is therefore **valid and accepted by every node**. Two things stop a large payload
from landing: the **relay/mempool policy** of the nodes that build blocks, and **proof of work**.
An own miner removes the first; it cannot remove the second. The block must still carry valid PoW
(legacy Scrypt or AuxPoW), so the lane must have hashpower — rented, merged, or its own.

The SoqNFT Lane is a **sequencer**, not a consensus change. It does not create a sidechain, does
not alter the chain, and does not custody funds. It is one (or more) permissionless miners that
include SoqNFT transactions in the blocks they mine.

### 5.2 Two build paths (A and B)

Both paths produce a **consensus-valid** block. They differ in **where the policy bypass lives**:
**A** keeps the tx in a relaxed-policy node's mempool; **B** bypasses the mempool and inserts the tx
into the block directly. **Both need PoW** — no path avoids the hashpower requirement. (A/B here are
the two block-build paths; the ownership options in §0 are a different A/B.)

**Chosen: B.** The SoqNFT Lane uses the external block builder because it needs no policy patch and
it can **batch many mints into one block**, sharing one PoW across all of them (see §5.2.2.1). A is
kept as the fallback for a long-running, node-integrated lane.

**Decision: B is the chosen miner path.** B needs no policy patch, batches many mints into one
block (one PoW for N items), and keeps the production node unmodified. A remains documented as the
alternative for operators who want a persistent relaxed-policy mempool. See §5.2.5 for batching.

#### 5.2.1 Path A — relaxed-policy SoqNFT Node + own miner

**A1. Run the node** with relaxed policy and mining enabled:

```
soqucoind -enablemining=1 -datacarrier=1 -datacarriersize=1000000 \
  -blockmaxweight=4000000 -maxmempool=300 -rpcuser=... -rpcpassword=...
```

- `-enablemining=1` is **mandatory on mainnet**. Mining RPCs (`getblocktemplate`, `generate`,
  `generatetoaddress`, `createauxblock`, `getauxblock`, `submitauxblock`) are disabled during the
  launch period; without the flag `getblocktemplate` returns
  `-32601 Mining RPCs are disabled (launch-period default on mainnet)`.
- `-acceptnonstdtxn=1` is **not available on mainnet**: `init.cpp:1101` aborts with
  `acceptnonstdtxn is not currently supported for main chain`. So A cannot turn off standardness
  wholesale; it stays within the relaxed flags or uses a patched build.
- The node syncs with the public network but is **not** a public relay; it is a block-building node.

**A2. Policy limits and patches** (pick one):

- **Single OP_RETURN, no patch:** set `-datacarriersize` ≥ payload size. A 200 kB payload is
  ~800,000 WU *before* tx overhead, and `IsStandardTx` rejects `weight >= 800,000` (`tx-size`).
  Keep the payload ≤ ~199,900 B, or accept a patch (A2-patch).
- **Multiple OP_RETURN outputs:** `IsStandardTx` rejects `nDataOut > 1` (`multi-op-return`)
  unconditionally. Patch the check in the lane build, or keep one OP_RETURN.
- **v6 witness carrier:** 200 kB of witness bytes = 200,000 WU, comfortably under 800k. But v6 is
  non-standard pre-activation (anyone-can-spend), so A needs the patch or path B.
- **A2-patch:** in `src/policy/policy.cpp`, remove/relax the `multi-op-return` check and raise
  `MAX_STANDARD_TX_WEIGHT` (e.g. to `4,000,000`) for the lane build. This is a **policy-only**
  patch; consensus is unchanged. Do not run it on a public relay node.

**A3. Submit the tx** directly to A's node with `sendrawtransaction` (not P2P). A's relaxed mempool
accepts it; the tx never needs to relay across the public network.

**A4. Mine the template:** `getblocktemplate` → external Scrypt miner → `submitblock`; or
`createauxblock`/`getauxblock`/`submitauxblock` for AuxPoW; or `generatetoaddress` for testing.
Rent Scrypt hashpower (e.g. NiceHash) or merge-mine. The miner does **not** need majority — it only
needs to find a block occasionally.

#### 5.2.2 Path B — external block builder (no policy patch) — **chosen**

**B is the chosen miner path.** It needs no policy patch and it naturally batches many SoqNFT
mints into one block (one PoW for N items, see §5.2.5). A is kept as the fallback for a
long-running production lane.

**B1. Get a template** from a node with `-enablemining=1` (`getblocktemplate`), or build the header
from `getblockchaininfo` + the last 240 blocks (DigiShield). `submitblock` is callable without
`-enablemining=1`; only the template-producing RPCs are gated.

**B2. Insert the signed SoqNFT txs** directly into the template's tx list, bypassing the mempool.
Batch **N mint txs** (see §5.2.5), recompute the merkle root and the witness commitment (if any tx
carries witness data), and set the coinbase value.

**B3. Mine the header** (legacy Scrypt or AuxPoW) and call `submitblock <hex>`. Consensus accepts
the block because `CheckBlock`/`CheckTransaction` do not run `fRequireStandard`; the tx's size or
multiple OP_RETURNs are irrelevant to consensus.

**B4. No policy patch is needed.** B is the cleanest path for batched 200 kB txs and for
censorship-resistant inclusion. It still needs PoW; `-enablemining=1` is only needed if you want
the node to produce the template. Legacy Scrypt solo mining is enough (`fAllowLegacyBlocks = true`),
so no parent-chain merge-mining is required.

#### 5.2.3 A vs B

| | A — relaxed node + miner | B — external builder |
|---|---|---|
| Status | reference alternative | **chosen for the SoqNFT Miner** |
| Policy patch | needed for >1 OP_RETURN or ≥800k WU; not for a single OP_RETURN ≤ ~199.9 kB | **none** |
| Mempool | uses the node's relaxed mempool | bypasses the mempool |
| Mining RPC | `-enablemining=1` required | `submitblock` works without it; `-enablemining=1` only for the template |
| Hashpower | **required** | **required** |
| Best for | repeated SoqNFT txs, a production lane | **batch mints in one block**, one-off, censorship-resistant inclusion |

#### 5.2.4 Shared components

1. **SoqNFT Submission API** — accepts signed raw SoqNFT transactions from wallets, validates
   them (signature, inputs, commitment, hash, collection rules), and submits them to A's node via
   `sendrawtransaction` or hands them to B's builder. This is the direct path that bypasses public
   P2P relay.
2. **Indexer** — the existing indexer, extended to parse SoqNFT commitments and extract content
   from any carrier. It is **miner-agnostic**: it accepts SoqNFT items from any block, whoever
   mined it.

#### 5.2.5 Batching multiple mints in one block (chosen miner mode)

The builder does **not** mine one mint per block. It accumulates signed mints and puts **as many as
fit** into a single block, so one PoW covers N items. This is the main economic reason to choose B.

**Capacity (verified limits):** block base ≤ 1,000,000 B and block weight ≤ 4,000,000 WU
(`MAX_BLOCK_BASE_SIZE`, `MAX_BLOCK_WEIGHT`).

| Carrier | Per 200 kB mint | Mints per block | Binding limit |
|---|---|---|---|
| OP_RETURN (1) | ~800k WU base | **~4–5** | base size 1 MB and weight 4M WU |
| witness v6 (2) | ~200k WU witness | **~19–20** | weight 4M WU; base size negligible |
| witness v6, 4 kB item | ~4k WU | **hundreds** | base size / tx overhead |

For a literal 200 kB image, **v6 witness is the right carrier** for batching: ~19–20 mints per block
instead of ~4–5. A ~1 MB image needs the v6 carrier too (one tx per block).

**Builder steps:**
1. **Queue:** collect signed mints from the SoqNFT Submission API for a batch window (e.g. 10–60 min).
2. **Validate all:** consensus validity, ML-DSA-44 signatures, input UTXOs exist and are unspent,
   commitment/SHA-256 match, collection cap/window, and **no duplicate inputs across the batch**
   (a double-spend anywhere invalidates the whole block).
3. **Order:** coinbase first, then mints. If a mint spends an output created by another tx in the
   same block, topologically sort (rare for mints; they spend independent token UTXOs).
4. **Build the block:** use `getblocktemplate` for the coinbase/height/version, or build from
   scratch. Insert the batch after the coinbase. Recompute the merkle root. If any tx carries
   witness data (v6 carrier), recompute the **witness commitment** in the coinbase (BIP141-style:
   `aa21a9ed` + hash of the witness merkle root, coinbase wtxid = 0).
5. **Check limits:** base ≤ 1 MB, weight ≤ 4M WU, sigops within budget. Drop the lowest-priority
   mints if over.
6. **Mine once:** find the PoW for the whole block (legacy Scrypt or AuxPoW) and `submitblock`.
7. **Indexer:** processes each mint tx independently; multiple SoqNFT items in one block are
   normal. Chunked content (carrier 4, v2) is reassembled by `content_hash` + `chunk_index`.

**Trade-offs:**
- **One PoW for N mints** — the fixed cost (~10 TH/s for ~1 h at current difficulty) is amortized.
- **Shared confirmation depth** — all N mints confirm or reorg together. For high-value items wait
  for `>= 288` confirmations (§13.3).
- **All-or-nothing validity** — one invalid tx kills the block. Validate the whole batch first.
- **Latency** — a batch window delays inclusion; small/standard mints can still use the public
  network.
- **Block-filling** — a full block is fine; the lane should not waste space. Target the v6 carrier
  for large payloads.

### 5.3 Submission flow

1. Wallet builds the mint tx: one `6a5d` Soqunes message (mint + commitment tags) + the carrier
   (OP_RETURN outputs or witness items). Signs with ML-DSA-44.
2. Wallet submits the raw tx to the SoqNFT Submission API (large payloads) or the public network
   (small payloads).
3. API validates: consensus validity, signature, inputs, commitment, SHA-256 match, collection
   exists, cap/window respected. Rejects malformed or over-cap mints.
4. API submits to the SoqNFT Node (path A) or hands the signed tx to the external builder (path B).
5. Path A: the SoqNFT Node accepts (relaxed policy) and puts it in its mempool. Path B: the builder
   inserts the tx directly into the block template.
6. The miner finds PoW for a block containing the tx (AuxPoW or legacy Scrypt).
7. The block propagates; all nodes accept it (consensus-valid).
8. The indexer parses the mint message, extracts the carrier, verifies the SHA-256, and records the
   item + content.

### 5.4 Mining flow (verified against mainnet)

- **Mining RPCs are off by default on mainnet.** Start the node with `-enablemining=1` to serve
  `getblocktemplate`, `generate`, `generatetoaddress`, `createauxblock`, `getauxblock`,
  `submitauxblock`. `submitblock` is still callable without the flag (it only decodes the hex).
- **Chain:** AuxPoW, chain id `0x5351`; `fAllowLegacyBlocks = true`, so **legacy Scrypt blocks are
  valid** and AuxPoW is optional. The live tip is an AuxPoW block from a merge-mining pool; a solo
  miner can produce a legacy Scrypt block instead.
- **Current mainnet (2026-11-17):** height ~51,245, difficulty ~9.5M, network ~720 TH/s, 60 s
  blocks. Expected time to find a block = `difficulty × 2^32 / hashrate`; at ~10 TH/s ≈ 1.1 h,
  at ~1 TH/s ≈ 11 h. Rent a few TH/s for a few hours; no majority needed.
- **Path B (chosen):** the external builder inserts the batch into the template itself, mines the
  header once, and calls `submitblock`. **Path A:** the SoqNFT Miner uses `getblocktemplate` from
  the SoqNFT Node and `submitblock` after finding the PoW.
- **Batching:** the builder accumulates signed mints and puts as many as fit in one block (§5.2.5).
  One PoW covers the whole batch; ~4–5 × 200 kB OP_RETURN or ~19–20 × 200 kB v6 witness.
- It can include non-SoqNFT txs too; it is a normal miner with an extra mempool.
- It can rent hashpower (e.g. NiceHash Scrypt) or merge-mine. It does not need majority.
- It should be **permissionless**: anyone can run a SoqNFT Miner. The protocol does not designate
  a single miner, and the indexer does not privilege one.

### 5.5 What the miner does NOT do

- It does not change consensus rules or create a new chain.
- It does not custody funds; it only includes transactions.
- It does not guarantee inclusion; it is a sequencer with censorship risk.
- It does not replace the standard relay; ordinary Soqunes txs still use the public network.
- It does not make the payload "standard" — the tx remains non-standard and is not relayed by
  default nodes. Only the block is standard.
- It does not bypass proof of work; the block must still carry valid PoW.

### 5.6 Economics and security

- **Cost is block space + hashpower.** A 200 kB OP_RETURN tx is ~800k WU (≈20 % of a 4M WU block);
  a ~1 MB payload fills a block. The miner also pays for the PoW: at ~9.5M difficulty / ~720 TH/s,
  ~10 TH/s for ~1 h is enough to find a block with good probability. **Batching multiple mints in
  one block amortizes the PoW**: one ~1 h mining cost covers N items (§5.2.5). The user can pay a
  fee to the miner, or the collection creator can operate a fee-free lane.
- **Censorship:** the miner can exclude a tx. Users can run their own miner or use another one.
  The indexer accepts any block, so the protocol is not tied to one sequencer.
- **Reorgs:** the miner's hashrate is the chain's security. A majority miner can reorg SoqNFT
  items like any other tx. The SoqNFT Lane adds no new trust assumption beyond the chain's
  existing miner trust.
- **Chain bloat:** large payloads are permanent. The SoqNFT Lane should price block space
  honestly; it is not a free data dump. The reference carrier (0) is the low-bloat option.

---

## 6. Future-proof guarantees

### 6.1 Carrier-agnostic protocol
The commitment is in the mint message; the carrier is a tag. The indexer extracts content from
OP_RETURN, v6 witness, or v12–v16 witness using the same commitment. A change of carrier does not
change the protocol, the collection, or the item identity.

### 6.2 Versioned commitment
The commitment tags are versioned by the `carrier` tag and the message's tag set. New tags can be
added without breaking old indexers; unknown tags are ignored. The `content_hash` is the invariant:
even if a future carrier is unknown to an old indexer, the hash still verifies the bytes when they
are available.

### 6.3 Content-addressed storage
Content is stored by SHA-256. The indexer can deduplicate identical content across items and keep
it immutable. The on-chain commitment is the anchor; the content store is a cache.

### 6.4 No consensus change required
v1 (reference) and v1.5 (SoqNFT Lane) require **no consensus change** — only node policy and an
optional miner. The chain stays as it is. The SoqNFT Lane's blocks are consensus-valid **and must
carry valid PoW**: a block without it is rejected with `high-hash`. The lane needs hashpower; it
does not change the rules.

### 6.5 Path to v6
The end-state is **v6 P2WSH-Dilithium activation** (BIP9 bit 10, 95 % threshold, Halborn audit,
APO coupling). After activation:
- The same commitment tags work unchanged.
- The same envelope rides in v6 witness, now **standard** and **script-committed**.
- The SoqNFT Lane becomes optional (priority/fee-free inclusion), not required.
- No re-indexing and no protocol change: the indexer already extracts v6 carriers.

This is the "forever" path: a consensus-native, standard, script-committed carrier that does not
expire. The SoqNFT Lane is the bridge that makes large payloads possible before v6.

---

## 7. Indexer changes

### 7.1 New tables

- **`soqnft_content`** — content-addressed store:
  `hash BLOB PRIMARY KEY`, `content_type INT`, `size INT`, `bytes BLOB`, `first_height INT`,
  `first_txid TEXT`. Append-only; safe to keep across reorgs (it is just bytes). An admin job can
  garbage-collect unreferenced content.
- **`soqnft_items`** — per-item metadata:
  `txid TEXT`, `soqune_id INT`, `item_index INT`, `content_hash BLOB`, `content_type INT`,
  `content_len INT`, `carrier INT`, `label INT`, `height INT`, `created_at`.
  Unique on `(soqune_id, item_index)`.

`soqune_events` still records the mint; `soqnft_items` is the SoqNFT-specific view. Ownership and
transfers remain in `soqune_utxos` / `soqune_balances` (unchanged).

### 7.2 Commitment parsing

`protocol.parse` already collects tag/value pairs. Add the SoqNFT tags to the parsed result. A
mint with tags 100–109 is a SoqNFT item; a mint without them is a plain Soqunes mint.

### 7.3 Carrier extraction

A small, carrier-agnostic extractor:

- `carrier = 0` (reference): no bytes on-chain; look up `content_hash` in `soqnft_content` (or
  return a "reference" marker).
- `carrier = 1` (op_return): scan all `OP_RETURN` outputs of the tx **after** the `6a5d` message;
  concatenate pushes in vout order; verify SHA-256.
- `carrier = 2` (witness_v6): scan the witness stacks of v6 inputs; concatenate items in input
  order; verify SHA-256.
- `carrier = 3` (witness_v12_16): scan the witness stacks of v12–v16 inputs; concatenate; verify.
- `carrier = 4+`: reserved for split carriers across multiple txs (v2).

The extractor runs at block-processing time (the block data is already in memory), so the indexer
does not need to store witness blobs in `tx_outputs`. It stores the extracted bytes in
`soqnft_content`.

### 7.4 Verification

- If the extracted bytes' SHA-256 does not match the commitment, the item is a **cenotaph**
  (invalid) — same treatment as a malformed Soqunes message. The mint is still recorded as a plain
  mint if the Soqunes tags are valid, but no SoqNFT item is created.
- If the carrier is unavailable (e.g. v6 tx seen by an old indexer), the item is recorded as
  **pending** with the commitment; the content is filled when the carrier is understood. The hash
  makes this safe: the content can be verified later.

### 7.5 Rollback

`rollback_protocol(fork)` deletes `soqnft_items` above the fork (height-stamped) and leaves
`soqnft_content` (content-addressed, immutable). If a block is reorged out, the item disappears;
the content bytes remain available for a future re-mint with the same hash. The indexer should
expose `confirmations` and a `final` flag (e.g. `confirmations >= 288`) so clients can wait for the
reorg horizon.

### 7.6 Sat / inscription tracking (option B, implemented)

The indexer maintains an Ordinals-style sat layer in the same per-block transaction as the chain
and protocol state:

- **`sat_ranges`** — `(txid, vout, seq, start_sat, end_sat, height, spent_by_txid, spent_height)`.
  Every output is backed by one or more half-open ranges `[start_sat, end_sat)`. Sats are numbered
  monotonically in chain order; a coinbase mints new sats at `MAX(end_sat)`.
- **`inscriptions`** — `inscription_id` (`<txid>i<index>`), `txid`, `vout`, `sat`, `address`,
  `content_type`, `content_len`, `content_hash`, `parent`, `metaprotocol`, `pointer`, `content`
  (hex text), `height`, `timestamp`, `spent_by_txid`, `spent_height`.
- **`inscription_transfers`** — one row per sat movement (from/to address, txid, height).
- **`inscription_undo`** — pre-move owner/vout for reorg rollback.
- **`sat_meta`** — reserved for sat-layer metadata.

Semantics:

- **Assignment** is FIFO ("first sat"): the sat ranges of a tx's inputs are distributed to its
  outputs in output order. Non-coinbase transactions are processed first; the coinbase pool is
  `[counter, counter + value_out)`.
- **Binding**: `find_envelopes(tx)` scans `vin[].txinwitness` and OP_RETURN outputs. An inscription
  binds to the sat at `pointer` (default 0) of its tx's sat pool and to the output that holds it.
- **Transfers**: when a sat is spent, its inscription moves to the output whose range contains it;
  a row is appended to `inscription_transfers`.
- **Rollback**: `sat_tracking.rollback(fork)` restores owners from `inscription_undo`, deletes
  ranges/inscriptions/transfers above the fork, and clears `spent_by_*` flags on surviving ranges.
  `reset_chain` also clears the sat tables.

Simplifications (v1): fee sats are dropped rather than reassigned to the coinbase; content is
stored as hex text; an inscription whose sat is dropped as a fee stays at its last owner. These are
indexer-side choices and do not affect consensus.

### 7.7 Collections (Ordinals-style provenance)

A **collection** is a parent inscription; its **items** are the inscriptions that reference it
through the `parent` tag (tag 3). This mirrors the Ordinals provenance model
(`docs.ordinals.com/inscriptions/provenance.html`):

- **Parent encoding**: canonical Ordinals binary — 32-byte txid (little-endian) followed by the
  little-endian inscription index with trailing zero bytes omitted. `inscriptions.encode_inscription_id`
  / `parse_inscription_id` convert to/from the text form `<txid>i<n>`; legacy ASCII parent values are
  still accepted.
- **Provenance rule**: a `parent` reference is only recorded when the parent inscription's sat is
  spent as one of the item transaction's inputs (enforced in `sat_tracking._parent_valid`). Otherwise
  the item is indexed but with `parent = NULL`, exactly like Ordinals ignoring an unspent parent.
- **Nesting**: a parent may itself be a child, so collections nest; a collection is closed by burning
  its parent inscription (its sat can no longer be spent).
- **Queries** (`soqindexer/collections.py`): `list_collections` (parents with item counts and parent
  metadata), `get_collection` (parent + direct items), `children`, `child_count`, `ancestors`
  (walk parents to the root).

Because items are inscribed on the parent's sat, a parent and its children share that sat and move
together through spends — their owners stay consistent by construction.

### 7.8 Traits (Ordinals properties)

Ordinals traits are carried in the **properties** field (tag 17), a CBOR value with a strict schema
(`docs.ordinals.com/inscriptions/properties.html`). Traits live at `properties[1][1]`
(Attributes -> Traits), a map of unique text names to bool/int/float/`null`/text.

- **Decoding**: `soqindexer/cbor.py` is a small dependency-free definite-length CBOR decoder;
  `inscriptions.properties_traits(properties, encoding)` returns the trait map.
- **Long values**: data pushes are capped at 520 bytes, so properties longer than that are split
  across several tag-17 fields and concatenated on decode (`encode_envelope(properties=…)` does the
  split automatically).
- **Compression**: tag 19 may be `"br"` (Brotli). If the optional `brotli` package is installed the
  indexer decompresses it (with the 4 MB / 30:1 limits); otherwise traits are skipped, never fatal.
- **Storage**: `inscriptions.metadata` (tag 5, free-form) and `inscriptions.properties` (hex) are
  stored; extracted traits land in the `traits` table `(inscription_id, name, value, value_type,
  height)`, indexed by name/value for filtering. `sat_tracking.rollback` clears traits above the fork.
- **Authoring**: `inscriptions.encode_properties(traits, title=…)` builds the CBOR value to pass to
  `encode_envelope`.

---

## 8. Lifecycle

1. **Create collection** — `etch DEMOCATS {amount:1, cap:100, div:0}` (+ optional collection
   metadata commitment).
2. **Mint item** — `mint` (1 unit) to the recipient output + commitment tags + carrier.
   - Enforced: `cap` not exceeded; window respected; exactly one item per mint tx (existing rules).
   - The commitment is atomic; the item is complete when the mint is mined.
3. **Transfer** — a normal Soqunes **transfer** (spend the token UTXO + `pointer`); the SoqNFT
   (content stays with the unit) moves to the new owner.
4. **Sweep** — unchanged (token leftover → treasury).
5. **Settle complete** — a collection is "minted out" when `minted == cap`.

---

## 9. Transfer & ownership

- Transfer = spend the token UTXO with a `pointer` (existing path). The indexer additionally
  follows the bound sat through the spend (sat layer, §7.6).
- A SoqNFT is indivisible (`divisibility = 0`); sending "half a SoqNFT" is impossible.
- Wallet view: a SoqNFT appears as an asset line (collection name + `#index` + content preview);
  Sending = a normal send.

---

## 10. Rollback

Unchanged model: chain rows and protocol state commit per block; `rollback_protocol(fork)` clears
`soqune_events`, `soqnft_items`, token UTXOs and balances above the fork. `soqnft_content` is
content-addressed and kept. A SoqNFT item disappears on reorg like any other protocol event.
The sat layer rolls back in the same transaction: `sat_tracking.rollback(fork)` restores inscription
owners and removes sat ranges/transfers above the fork.

---

## 11. CLI / API (shipped)

```
soqindexer inscriptions                 # list inscriptions
soqindexer inscription <inscription_id> # one inscription + owner + content
soqindexer sat <n>                      # sat range, owner and bound inscription
soqindexer sats <txid> [--vout N]       # sat ranges of an output
soqindexer collections [--min-items N]  # collections (parents + item counts)
soqindexer collection <parent_id>       # one collection: parent + items (+ ancestors)
soqindexer traits <inscription_id>      # Ordinals properties/traits of an inscription
```

API: `GET /api/nft/collections`, `GET /api/nft/collection/{collection_id}`,
`GET /api/nft/content/{inscription_id}`.

---

## 12. Naming

```
Asset class : SoqNFT           (headline: SoqNFT — quantum-resistant NFTs)
Collection  : <NAME>           e.g. DEMOCATS   (on-chain etch name)
Item        : <NAME> #<index>  e.g. DEMOCATS #7
```

**Brand:** **SoqNFT** is both the user-facing name and the internal protocol/codename
(SoqNFT Lane, `soqnft_*` tables, `soqnft_carrier.py`).

---

## 13. Security & operational notes

### 13.1 Miner centralization
The SoqNFT Lane is a sequencer. A single miner can censor SoqNFT txs. The protocol is
permissionless: anyone can run a SoqNFT Miner, and the indexer accepts any block. The chain's
existing miner concentration (e.g. a dominant merge-mining pool) is the real security boundary, not
the SoqNFT Lane.

### 13.2 Censorship
A miner can exclude a SoqNFT tx. Users can run their own miner or use another. The commitment in
the mint message is the anchor; if the tx is never mined, the item does not exist (there is no
half-minted item).

### 13.3 Reorgs and confirmations
SoqNFT ownership is as final as the block depth. For high-value items, wait for `>= 288`
confirmations (the reorg horizon). For display, 1–6 confirmations is fine. The indexer exposes
`confirmations` and `final`.

### 13.4 Cost
Block space and hashpower are the cost. A 200 kB OP_RETURN tx is ~800k WU; a ~1 MB payload fills a
block. The lane also pays for PoW: ~10 TH/s for ~1 h at current mainnet difficulty finds a block
with good probability. **Batching amortizes the PoW across N mints**: per-mint cost = PoW/N +
space. The SoqNFT Lane should price both honestly. The reference carrier (0) is the cheap option.

### 13.5 Chain bloat
Large payloads are permanent. Use the reference carrier for large files unless on-chain bytes are
required. The SoqNFT Lane is not a free data dump.

---

## 14. Roadmap

### v1 — content-by-reference (shipped)
- Commitment tags in the mint message; `carrier = 0`.
- Content stored in the indexer's content store (or IPFS/Arweave), keyed by SHA-256.
- Works with today's standardness; no miner, no policy change.

### v1.5 — SoqNFT Lane (own miner, shipped/used)
- `carrier = 1` (OP_RETURN) or `carrier = 2` (witness v6) via the SoqNFT Lane.
- **Path B (chosen):** external block builder (no policy patch) + `submitblock`; batches multiple
  mints per block (one PoW for N items).
- **Path A:** relaxed-policy SoqNFT Node + SoqNFT Submission API + SoqNFT Miner (alternative).
- Both need **PoW/hashpower**; large payloads on-chain today; consensus-valid blocks; no consensus
  change.
- Explicitly a **bridge**, not the end-state.

### v2 — v6 activation (roadmap)
- Activate v6 P2WSH-Dilithium (BIP9 bit 10, 95 %, Halborn audit, APO coupling).
- `carrier = 2` (witness v6) becomes standard and script-committed.
- The SoqNFT Lane becomes optional; the same commitment works unchanged.
- No re-indexing; the indexer already extracts v6 carriers.

### v3 — sat-tracking (shipped)
- Option B (Ordinals-style sat provenance) is implemented in the indexer: `sat_ranges`,
  `inscriptions`, `inscription_transfers`, `inscription_undo` (§7.6). Fee-sat reassignment and
  content chunking remain future refinements.

---

## 15. Open questions

1. `content_type` enum vs MIME — enum for compactness, mapped to MIME in the indexer.
2. Chunking across multiple txs (carrier 4) — v2; v1 keeps one tx per item.
3. Duplicate-content policy — allow identical content; deduplicate storage by hash.
4. Collection closure — a collection is **closed by burning its parent inscription**; there is no `cap`.
5. Royalties / creator split — **out of scope** for v1 (no enforced marketplace).
6. SoqNFT Lane fee policy — fee-free lane vs fee market; leave to the miner operator.
7. v12–v16 bridge — use only as a last resort; document the expiry risk.
8. Hashpower budget — rent vs merge-mine; the lane must be economically viable at ~9.5M
   difficulty (~10 TH/s for ~1 h per block). Path B is chosen and needs only PoW; path A needs a
   policy patch. Batch size is set by block weight (§5.2.5).

---

## 16. Non-goals (v1)

- No enforced royalties, no marketplace contract.
- No requirement that content be on-chain; the reference carrier is a first-class option.
- No consensus change; the SoqNFT Lane is a policy/operational bridge.
