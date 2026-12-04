"""SoqNFT carrier layer (SoqNFT.md §4.3).

Pure functions, no I/O. Packs raw SoqNFT content into the on-chain carriers the SoqNFT
Lane miner places in a block:

- OP_RETURN outputs (carrier 1): chunked pushes, up to ~1 MB per block.
- witness v6 stack items (carrier 2): <=80 B items, <=100 per input, <=4 MB per block.
- witness v12-v16 stack items (carrier 3): same layout, no script execution.

The commitment itself (`codec.soqnft_encode_mint`) stays in the mint tx's single
OP_RETURN; the raw content rides in the carrier outputs/witness of the same tx. These
functions produce the scripts/stacks; the miner assembles them into a block template and
signs/submits it.

Weight figures here are *payload* weight only (the bytes of content). The miner accounts
for tx overhead (version, inputs, Dilithium signature/pubkey, output framing) separately,
so these helpers stay simple and deterministic.
"""
from . import codec

MAX_STANDARD_OP_RETURN = 83
MAX_STANDARD_TX_WEIGHT = 800_000
MAX_BLOCK_BASE_SIZE = 1_000_000
MAX_BLOCK_WEIGHT = 4_000_000
V6_ITEM_SIZE = 80
V6_MAX_ITEMS = 100
V6_SCRIPT_SIZE = 3600

# Default chunk for a relaxed-policy lane node: 200 kB stays under the 800k WU per-tx
# ceiling (base bytes cost 4 WU/B).
OP_RETURN_MAX_CHUNK = 200_000
# Payloads at or below this stay in the simple single-output OP_RETURN path; larger
# payloads switch to the cheaper witness-v6 carrier. This is a policy choice, not a
# consensus limit — both carriers are valid on the lane.
OP_RETURN_PREFERRED_MAX = 4096

CARRIER_REFERENCE = codec.SOQNFT_CARRIER["reference"]
CARRIER_OP_RETURN = codec.SOQNFT_CARRIER["op_return"]
CARRIER_WITNESS_V6 = codec.SOQNFT_CARRIER["witness_v6"]
CARRIER_WITNESS_V12_16 = codec.SOQNFT_CARRIER["witness_v12_16"]


def _push_data(payload):
    """Bitcoin script push for an arbitrary byte string (direct, PUSHDATA1/2/4)."""
    payload = bytes(payload)
    n = len(payload)
    if n <= 75:
        return bytes([n]) + payload
    if n <= 0xFF:
        return bytes([0x4C, n]) + payload
    if n <= 0xFFFF:
        return bytes([0x4D, n & 0xFF, (n >> 8) & 0xFF]) + payload
    return bytes([0x4E]) + n.to_bytes(4, "little") + payload


def _read_push(script):
    """Inverse of `_push_data`: parse the pushed bytes from a script fragment."""
    script = bytes(script)
    if not script:
        raise ValueError("empty push")
    op = script[0]
    if op <= 75:
        size, start = op, 1
    elif op == 0x4C:
        size, start = script[1], 2
    elif op == 0x4D:
        size, start = int.from_bytes(script[1:3], "little"), 3
    elif op == 0x4E:
        size, start = int.from_bytes(script[1:5], "little"), 5
    else:
        raise ValueError(f"not a push opcode: 0x{op:02x}")
    return script[start:start + size]


def op_return_script(payload):
    """`OP_RETURN <push payload>` as hex. No size cap — the lane's policy sets that."""
    return (b"\x6a" + _push_data(payload)).hex()


def op_return_payload(script_hex):
    """Inverse of `op_return_script`: return the pushed payload bytes."""
    raw = bytes.fromhex(script_hex)
    if not raw or raw[0] != 0x6A:
        raise ValueError("not an OP_RETURN script")
    return _read_push(raw[1:])


def chunk_bytes(data, size):
    """Split `data` into consecutive chunks of at most `size` bytes (empty input -> [b""])."""
    data = bytes(data)
    if size <= 0:
        raise ValueError("chunk size must be positive")
    chunks = [data[i:i + size] for i in range(0, len(data), size)]
    return chunks or [b""]


def build_op_return_carrier(data, max_chunk=OP_RETURN_MAX_CHUNK):
    """Chunk content into one or more OP_RETURN script hexes (carrier 1).

    Each output carries up to `max_chunk` bytes; concatenating the pushes in vout order
    reproduces the original content.
    """
    return [op_return_script(chunk) for chunk in chunk_bytes(data, max_chunk)]


def build_witness_v6_stack(data, item_size=V6_ITEM_SIZE):
    """Chunk content into v6 witness stack items of at most `item_size` bytes (carrier 2).

    Raises `ValueError` if the content needs more than `V6_MAX_ITEMS` items, which would
    exceed the per-input policy ceiling; the caller then splits across multiple inputs.
    """
    items = chunk_bytes(data, item_size)
    if len(items) > V6_MAX_ITEMS:
        raise ValueError(
            f"content needs {len(items)} items > {V6_MAX_ITEMS} per v6 input"
        )
    return items


def build_witness_v6_inputs(data, item_size=V6_ITEM_SIZE, max_items=V6_MAX_ITEMS):
    """Split content into v6 witness inputs, each carrying <= `max_items` stack items."""
    items = chunk_bytes(data, item_size)
    inputs = [items[i:i + max_items] for i in range(0, len(items), max_items)]
    return inputs or [[]]


def estimate_weight(carrier, content_len, n_inputs=1):
    """Payload weight in WU for a carrier's content bytes.

    OP_RETURN and base bytes cost 4 WU/B; witness bytes cost 1 WU/B. This is the payload
    contribution only; tx overhead (including ~3,900 WU per Dilithium input) is added by
    the miner. `n_inputs` is accepted for API symmetry and does not change payload weight.
    """
    if carrier == CARRIER_OP_RETURN:
        return 4 * content_len
    if carrier in (CARRIER_WITNESS_V6, CARRIER_WITNESS_V12_16):
        return content_len
    return 0


def select_carrier(content_len, lane_available=True):
    """Pick the carrier for `content_len` bytes.

    - no lane or no content -> reference (off-chain lookup)
    - small payload         -> OP_RETURN (single output, simplest)
    - larger payload        -> witness v6 (4x cheaper, kB-MB per tx)
    """
    if content_len <= 0 or not lane_available:
        return CARRIER_REFERENCE
    if content_len <= OP_RETURN_PREFERRED_MAX:
        return CARRIER_OP_RETURN
    return CARRIER_WITNESS_V6


def carrier_plan(content_len, lane_available=True):
    """Pick a carrier for `content_len` bytes and describe how it is laid out.

    Returns a dict with `carrier`, `chunks` (outputs or stack items), `inputs` (witness
    v6 only), `weight` (payload WU) and `standard` (relayable without the lane).
    """
    carrier = select_carrier(content_len, lane_available)
    if carrier == CARRIER_REFERENCE:
        return {"carrier": carrier, "chunks": 0, "inputs": 0, "weight": 0, "standard": True}
    if carrier == CARRIER_OP_RETURN:
        chunks = len(chunk_bytes(b"\x00" * content_len, OP_RETURN_MAX_CHUNK))
        return {"carrier": carrier, "chunks": chunks, "inputs": 0,
                "weight": estimate_weight(carrier, content_len), "standard": False}
    inputs = build_witness_v6_inputs(b"\x00" * content_len)
    return {"carrier": carrier, "chunks": len(inputs), "inputs": len(inputs),
            "weight": estimate_weight(carrier, content_len, len(inputs)), "standard": False}
