"""Inscription envelope codec — pure on-chain inscriptions (Ordinals-style).

An inscription is a script (a witnessScript in witness v6/v12-v16, or an
OP_RETURN payload) of the form::

    OP_FALSE OP_IF "ord" <tag> <push> ... OP_ENDIF

Tags follow the Ordinals numbering (single-byte opcodes, OP_0/OP_1..OP_16):

    0  content          raw bytes
    1  content_type     UTF-8 MIME type
    2  pointer          integer as text
    3  parent           parent inscription id ("<txid>i<n>")
    5  metadata         CBOR/JSON bytes
    7  metaprotocol     UTF-8
    9  chunk_index      integer as text (0-based)
    10 chunk_count      integer as text
    11 content_hash     32-byte SHA-256 of the full content

The same envelope works in a witnessScript and in an OP_RETURN output; the
indexer scans both. Large content is split into several envelopes that share a
`content_hash` and carry `chunk_index`/`chunk_count`; the indexer reassembles
them by (txid, content_hash) in chunk order.

Pure functions, no I/O.
"""
import hashlib
import re

OP_FALSE = 0x00
OP_IF = 0x63
OP_ENDIF = 0x68
OP_PUSHBYTES1 = 0x4C
OP_PUSHBYTES2 = 0x4D
OP_PUSHBYTES4 = 0x4E

TAG_CONTENT = 0
TAG_CONTENT_TYPE = 1
TAG_POINTER = 2
TAG_PARENT = 3
TAG_METADATA = 5
TAG_METAPROTOCOL = 7
TAG_CHUNK_INDEX = 9
TAG_CHUNK_COUNT = 10
TAG_CONTENT_HASH = 11
TAG_PROPERTIES = 17
TAG_PROPERTIES_ENCODING = 19

# Ordinals data pushes are limited to 520 bytes; longer properties CBOR is split
# across several tag-17 fields and concatenated before decoding.
PROPERTIES_PUSH_LIMIT = 520
PROPERTIES_MAX_DECOMPRESSED = 4_000_000
PROPERTIES_MAX_RATIO = 30

ORD_MARKER = b"ord"

# Canonical text inscription id: 64 hex txid + "i" + decimal index.
_IID_TEXT = re.compile(r"^[0-9a-f]{64}i\d+$")


def encode_inscription_id(inscription_id):
    """Text inscription id -> Ordinals binary (32-byte txid + little-endian index)."""
    txid, _, index = inscription_id.partition("i")
    if len(txid) != 64:
        raise ValueError("txid must be 64 hex chars")
    raw = bytes.fromhex(txid)[::-1]
    n = int(index)
    if n:
        raw += n.to_bytes((n.bit_length() + 7) // 8, "little")
    return raw


def parse_inscription_id(raw):
    """Ordinals binary parent value -> text inscription id (`<txid>i<n>`); None if short."""
    raw = bytes(raw)
    if len(raw) < 32:
        return None
    txid = raw[:32][::-1].hex()
    index = int.from_bytes(raw[32:], "little") if len(raw) > 32 else 0
    return "%si%d" % (txid, index)


def _decode_parent(value):
    """Tag 3 value: canonical binary (Ordinals) or legacy ASCII text id."""
    text = value.decode("ascii", "replace")
    if _IID_TEXT.match(text):
        return text
    if len(value) >= 32:
        parsed = parse_inscription_id(value)
        if parsed:
            return parsed
    return text



def _push(data):
    """Encode a data push (minimal encoding)."""
    n = len(data)
    if n < OP_PUSHBYTES1:
        return bytes([n]) + data
    if n <= 0xFF:
        return bytes([OP_PUSHBYTES1, n]) + data
    if n <= 0xFFFF:
        return bytes([OP_PUSHBYTES2]) + n.to_bytes(2, "little") + data
    return bytes([OP_PUSHBYTES4]) + n.to_bytes(4, "little") + data


def _tag(n):
    """Encode a tag as an opcode: 0 -> OP_0, 1..16 -> OP_1..OP_16, else push."""
    if n == 0:
        return b"\x00"
    if 1 <= n <= 16:
        return bytes([0x50 + n])
    return _push(bytes([n]))


def _read_push(script, i):
    """Read one push at offset i. Returns (data, next_offset)."""
    op = script[i]
    if op < OP_PUSHBYTES1:
        n = op
        return script[i + 1:i + 1 + n], i + 1 + n
    if op == OP_PUSHBYTES1:
        n = script[i + 1]
        return script[i + 2:i + 2 + n], i + 2 + n
    if op == OP_PUSHBYTES2:
        n = int.from_bytes(script[i + 1:i + 3], "little")
        return script[i + 3:i + 3 + n], i + 3 + n
    if op == OP_PUSHBYTES4:
        n = int.from_bytes(script[i + 1:i + 5], "little")
        return script[i + 5:i + 5 + n], i + 5 + n
    raise ValueError("bad push opcode 0x%02x" % op)


def _read_tag(script, i):
    """Read one tag at offset i. Returns (tag, next_offset)."""
    op = script[i]
    if op == 0x00:
        return 0, i + 1
    if 0x51 <= op <= 0x60:
        return op - 0x50, i + 1
    if op == 0x01:
        return script[i + 1], i + 2
    raise ValueError("bad tag opcode 0x%02x" % op)


def encode_envelope(content, content_type=None, parent=None, pointer=None,
                    metaprotocol=None, metadata=None, chunk_index=0,
                    chunk_count=1, content_hash=None, properties=None,
                    properties_encoding=None):
    """Build an inscription envelope script.

    `content` may be None (commitment-only envelope). `content_type` is a MIME
    string. `parent` is an inscription id. `pointer` is an int. `metadata` is
    bytes/str. `content_hash` is 32 bytes (SHA-256 of the full content).
    `properties` is CBOR bytes (Ordinals tag 17, split into <=520-byte pushes);
    `properties_encoding` is an optional encoding hint such as "br".
    """
    parts = [bytes([OP_FALSE, OP_IF]), _push(ORD_MARKER)]
    if content_type is not None:
        ct = content_type.encode() if isinstance(content_type, str) else content_type
        parts.append(_tag(TAG_CONTENT_TYPE) + _push(ct))
    if parent is not None:
        if isinstance(parent, str) and _IID_TEXT.match(parent):
            p = encode_inscription_id(parent)
        else:
            p = parent.encode() if isinstance(parent, str) else parent
        parts.append(_tag(TAG_PARENT) + _push(p))
    if pointer is not None:
        parts.append(_tag(TAG_POINTER) + _push(str(int(pointer)).encode()))
    if metaprotocol is not None:
        mp = metaprotocol.encode() if isinstance(metaprotocol, str) else metaprotocol
        parts.append(_tag(TAG_METAPROTOCOL) + _push(mp))
    if metadata is not None:
        md = metadata.encode() if isinstance(metadata, str) else metadata
        parts.append(_tag(TAG_METADATA) + _push(md))
    if properties_encoding is not None:
        pe = properties_encoding.encode() if isinstance(properties_encoding, str) else properties_encoding
        parts.append(_tag(TAG_PROPERTIES_ENCODING) + _push(pe))
    if properties is not None:
        pr = properties.encode() if isinstance(properties, str) else bytes(properties)
        for start in range(0, len(pr), PROPERTIES_PUSH_LIMIT) or [0]:
            parts.append(_tag(TAG_PROPERTIES) + _push(pr[start:start + PROPERTIES_PUSH_LIMIT]))
    if chunk_count > 1 or chunk_index > 0:
        parts.append(_tag(TAG_CHUNK_INDEX) + _push(str(int(chunk_index)).encode()))
        parts.append(_tag(TAG_CHUNK_COUNT) + _push(str(int(chunk_count)).encode()))
    if content_hash is not None:
        h = content_hash if isinstance(content_hash, bytes) else bytes.fromhex(content_hash)
        if len(h) != 32:
            raise ValueError("content_hash must be 32 bytes")
        parts.append(_tag(TAG_CONTENT_HASH) + _push(h))
    if content is not None:
        c = content.encode() if isinstance(content, str) else content
        parts.append(_tag(TAG_CONTENT) + _push(c))
    parts.append(bytes([OP_ENDIF]))
    return b"".join(parts)


def decode_envelope(script):
    """Parse an inscription envelope. Returns a dict or None.

    Keys: content, content_type, parent, pointer, metaprotocol, metadata,
    chunk_index, chunk_count, content_hash. Missing tags are absent.
    """
    if not script:
        return None
    try:
        script = bytes(script)
    except (TypeError, ValueError):
        return None
    marker = bytes([OP_FALSE, OP_IF]) + _push(ORD_MARKER)
    start = script.find(marker)
    if start < 0:
        return None
    i = start + len(marker)
    result = {}
    props_parts = []
    closed = False
    try:
        while i < len(script):
            if script[i] == OP_ENDIF:
                closed = True
                break
            tag, i = _read_tag(script, i)
            if i >= len(script):
                return None
            value, i = _read_push(script, i)
            if tag == TAG_CONTENT:
                result["content"] = value
            elif tag == TAG_CONTENT_TYPE:
                result["content_type"] = value.decode("utf-8", "replace")
            elif tag == TAG_PARENT:
                result["parent"] = _decode_parent(value)
            elif tag == TAG_POINTER:
                try:
                    result["pointer"] = int(value.decode("ascii"))
                except ValueError:
                    result["pointer"] = None
            elif tag == TAG_METAPROTOCOL:
                result["metaprotocol"] = value.decode("utf-8", "replace")
            elif tag == TAG_METADATA:
                result["metadata"] = value
            elif tag == TAG_PROPERTIES:
                props_parts.append(value)
            elif tag == TAG_PROPERTIES_ENCODING:
                result["properties_encoding"] = value.decode("ascii", "replace")
            elif tag == TAG_CHUNK_INDEX:
                try:
                    result["chunk_index"] = int(value.decode("ascii"))
                except ValueError:
                    result["chunk_index"] = 0
            elif tag == TAG_CHUNK_COUNT:
                try:
                    result["chunk_count"] = int(value.decode("ascii"))
                except ValueError:
                    result["chunk_count"] = 1
            elif tag == TAG_CONTENT_HASH:
                result["content_hash"] = value.hex()
    except (ValueError, IndexError):
        return None
    if not closed:
        return None
    if props_parts:
        result["properties"] = b"".join(props_parts)
    return result


def encode_properties(traits=None, title=None):
    """Build an Ordinals properties CBOR value (`{1: {0: title, 1: traits}}`).

    `traits` is a mapping of unique text names to bool/int/float/None/text.
    """
    from . import cbor
    attributes = {}
    if title is not None:
        attributes[0] = title
    if traits:
        attributes[1] = dict(traits)
    return cbor.dumps({1: attributes})


def properties_traits(properties, encoding=None):
    """Extract Ordinals traits from a properties field (tag 17).

    Traits live at `properties[1][1]` (Attributes -> Traits). Returns a dict of
    `{name: value}` where value is bool/int/float/None/text; empty if the field
    is missing, malformed or Brotli-compressed without the `brotli` package.
    """
    if not properties:
        return {}
    data = bytes(properties)
    if encoding == "br":
        try:
            import brotli  # optional
        except ImportError:
            return {}
        try:
            data = brotli.decompress(data)
        except Exception:
            return {}
        if len(data) > PROPERTIES_MAX_DECOMPRESSED:
            return {}
        if len(properties) and len(data) / len(properties) > PROPERTIES_MAX_RATIO:
            return {}
    from . import cbor
    try:
        obj = cbor.loads(data)
    except cbor.CborError:
        return {}
    attributes = obj.get(1) if isinstance(obj, dict) else None
    traits = attributes.get(1) if isinstance(attributes, dict) else None
    if not isinstance(traits, dict):
        return {}
    return {k: v for k, v in traits.items() if isinstance(k, str)}


def inscription_id(txid, index):
    return "%si%d" % (txid, index)


def sha256(data):
    return hashlib.sha256(data).digest()


def split_content(content, chunk_size):
    """Split bytes into chunks of at most `chunk_size` bytes."""
    return [content[i:i + chunk_size] for i in range(0, len(content), chunk_size)] or [b""]


def _decode_hex_envelope(hexstr):
    """Decode an envelope from a hex script/witness item; None if absent or invalid."""
    if not hexstr:
        return None
    try:
        raw = bytes.fromhex(hexstr)
    except (TypeError, ValueError):
        return None
    return decode_envelope(raw)


def find_envelopes(tx):
    """Find every inscription envelope in a verbose tx.

    Scans witness stack items (`vin[].txinwitness`) first, then OP_RETURN outputs
    (`scriptPubKey.type == "nulldata"`, or a script whose first opcode is OP_RETURN).
    Returns `[(index, envelope_dict)]` in encounter order; `index` is the stable
    inscription ordinal used in `<txid>i<index>`.
    """
    found = []
    for vin in tx.get("vin") or []:
        for item in vin.get("txinwitness") or []:
            env = _decode_hex_envelope(item)
            if env is not None:
                found.append((len(found), env))
    for out in tx.get("vout") or []:
        script = out.get("scriptPubKey") or {}
        hexstr = script.get("hex")
        if not hexstr:
            continue
        try:
            raw = bytes.fromhex(hexstr)
        except (TypeError, ValueError):
            continue
        if script.get("type") != "nulldata" and not raw.startswith(b"\x6a"):
            continue
        env = decode_envelope(raw)
        if env is not None:
            found.append((len(found), env))
    return found
