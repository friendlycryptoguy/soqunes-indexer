"""Minimal, dependency-free CBOR decoder (RFC 8949, definite lengths).

Only what Ordinals properties/metadata need: unsigned/negative ints, byte and
text strings, arrays, maps, tags (transparently unwrapped), booleans, null and
half/single/double floats. Indefinite-length items raise `CborError` (the
Ordinals properties schema forbids them).

Pure functions, no I/O.
"""
import struct


class CborError(ValueError):
    pass


def _read_len(data, offset, additional):
    if additional < 24:
        return additional, offset
    sizes = {24: 1, 25: 2, 26: 4, 27: 8}
    size = sizes.get(additional)
    if size is None:
        raise CborError("indefinite or reserved additional info %d" % additional)
    end = offset + size
    if end > len(data):
        raise CborError("truncated length")
    return int.from_bytes(data[offset:end], "big"), end


def _decode(data, offset):
    if offset >= len(data):
        raise CborError("truncated item")
    initial = data[offset]
    offset += 1
    major = initial >> 5
    additional = initial & 0x1F

    if major == 0:
        return _read_len(data, offset, additional)
    if major == 1:
        value, offset = _read_len(data, offset, additional)
        return -1 - value, offset
    if major in (2, 3):
        size, offset = _read_len(data, offset, additional)
        end = offset + size
        if end > len(data):
            raise CborError("truncated string")
        chunk = bytes(data[offset:end])
        if major == 2:
            return chunk, end
        return chunk.decode("utf-8", "replace"), end
    if major == 4:
        size, offset = _read_len(data, offset, additional)
        items = []
        for _ in range(size):
            value, offset = _decode(data, offset)
            items.append(value)
        return items, offset
    if major == 5:
        size, offset = _read_len(data, offset, additional)
        mapping = {}
        for _ in range(size):
            key, offset = _decode(data, offset)
            value, offset = _decode(data, offset)
            mapping[key] = value
        return mapping, offset
    if major == 6:
        _tag, offset = _read_len(data, offset, additional)
        return _decode(data, offset)
    if major == 7:
        if additional == 20:
            return False, offset
        if additional == 21:
            return True, offset
        if additional == 22:
            return None, offset
        if additional == 23:
            return None, offset
        if additional == 25:
            return struct.unpack(">e", data[offset:offset + 2])[0], offset + 2
        if additional == 26:
            return struct.unpack(">f", data[offset:offset + 4])[0], offset + 4
        if additional == 27:
            return struct.unpack(">d", data[offset:offset + 8])[0], offset + 8
        raise CborError("unsupported simple value %d" % additional)
    raise CborError("unsupported major type %d" % major)


def loads(data):
    """Decode one CBOR item; raises `CborError` on malformed input."""
    value, offset = _decode(bytes(data), 0)
    return value


def _head(major, n):
    if n < 24:
        return bytes([(major << 5) | n])
    if n < 0x100:
        return bytes([(major << 5) | 24, n])
    if n < 0x10000:
        return bytes([(major << 5) | 25]) + n.to_bytes(2, "big")
    if n < 0x100000000:
        return bytes([(major << 5) | 26]) + n.to_bytes(4, "big")
    return bytes([(major << 5) | 27]) + n.to_bytes(8, "big")


def _encode(value):
    if value is None:
        return b"\xf6"
    if value is True:
        return b"\xf5"
    if value is False:
        return b"\xf4"
    if isinstance(value, int):
        return _head(0, value) if value >= 0 else _head(1, -1 - value)
    if isinstance(value, float):
        return b"\xfb" + struct.pack(">d", value)
    if isinstance(value, (bytes, bytearray)):
        return _head(2, len(value)) + bytes(value)
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _head(3, len(raw)) + raw
    if isinstance(value, (list, tuple)):
        return _head(4, len(value)) + b"".join(_encode(v) for v in value)
    if isinstance(value, dict):
        return _head(5, len(value)) + b"".join(_encode(k) + _encode(v) for k, v in value.items())
    raise CborError("cannot encode %r" % type(value).__name__)


def dumps(value):
    """Encode a Python value as definite-length CBOR bytes."""
    return _encode(value)
