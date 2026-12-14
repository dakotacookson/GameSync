"""Read and write big-endian save structures from one description, in both directions.

A schema is a list of fields:
    (key, type)               a number: u8 s8 u16 s16 u32 s32 u64
    (key, type, n)            n numbers;  (key, type, (n, m)) an n x m grid
    (key, [schema])           a structure; (key, [schema], n) n structures
    ("_name", "raw", n)       n bytes the ports do not keep (padding, unknown fields): carried
                              over from the save being replaced, and left out of comparisons
A key starting with "_" is never read from or written to a port's JSON.
"""
import struct

SIZES = {"u8": 1, "s8": 1, "u16": 2, "s16": 2, "u32": 4, "s32": 4, "u64": 8}
CODES = {"u8": "B", "s8": "b", "u16": "H", "s16": "h", "u32": "I", "s32": "i", "u64": "Q"}


def size_of(schema):
    total = 0
    for f in schema:
        total += _field_size(f)
    return total


def _count(n):
    if n is None:
        return 1
    if isinstance(n, tuple):
        return n[0] * n[1]
    return n


def _field_size(f):
    key, t = f[0], f[1]
    n = f[2] if len(f) > 2 else None
    if t == "raw":
        return n
    if isinstance(t, list):
        return size_of(t) * _count(n)
    return SIZES[t] * _count(n)


def _norm(t, v):
    """Fit a JSON number into the field (ports keep some flags as true/false)."""
    v = int(v or 0)
    bits = SIZES[t] * 8
    if t.startswith("u"):
        return v & ((1 << bits) - 1)
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >= 1 << (bits - 1) else v


def unpack(schema, data, off=0):
    """Fields of `data` (from `off`) as nested dicts and lists; '_' fields left out."""
    out = {}
    for f in schema:
        key, t = f[0], f[1]
        n = f[2] if len(f) > 2 else None
        size = _field_size(f)
        if t == "raw":
            pass
        elif isinstance(t, list):
            if n is None:
                out[key] = unpack(t, data, off)
            else:
                one = size_of(t)
                out[key] = [unpack(t, data, off + i * one) for i in range(n)]
        else:
            vals = list(struct.unpack_from(">%d%s" % (_count(n), CODES[t]), data, off))
            if n is None:
                val = vals[0]
            elif isinstance(n, tuple):
                val = [vals[i * n[1]:(i + 1) * n[1]] for i in range(n[0])]
            else:
                val = vals
            if not key.startswith("_"):
                out[key] = val
        off += size
    return out


def pack(schema, values, base=None, off=0):
    """Bytes for `values`; '_' fields and anything `values` lacks come from `base` (or zeros)."""
    size = size_of(schema)
    out = bytearray(base[off:off + size] if base is not None else bytes(size))
    pos = 0
    for f in schema:
        key, t = f[0], f[1]
        n = f[2] if len(f) > 2 else None
        fsize = _field_size(f)
        if t == "raw" or key.startswith("_") or values.get(key) is None:
            pos += fsize
            continue
        v = values[key]
        if isinstance(t, list):
            one = size_of(t)
            items = [v] if n is None else list(v)[:n]
            for i, item in enumerate(items):
                if item is None:
                    continue
                out[pos + i * one:pos + (i + 1) * one] = pack(
                    t, item, base, off + pos + i * one) if base is not None else pack(t, item)
        else:
            if n is None:
                flat = [v]
            elif isinstance(n, tuple):
                flat = [x for row in v for x in row]
            else:
                flat = list(v)
            cnt = _count(n)
            old = list(struct.unpack_from(">%d%s" % (cnt, CODES[t]), out, pos))
            flat = [_norm(t, x) for x in flat[:cnt]] + old[len(flat):cnt]
            struct.pack_into(">%d%s" % (cnt, CODES[t]), out, pos, *flat)
        pos += fsize
    return bytes(out)


def canonical(schema, data, off=0):
    """The save without the bytes ports do not keep: what two copies must agree on."""
    return pack(schema, unpack(schema, data, off))


def merge_json(dst, src):
    """Write `src` values into a port's JSON `dst`, keeping everything else it has (extra
    slots of a longer list, port-only keys, true/false flags stay true/false)."""
    if isinstance(dst, dict) and isinstance(src, dict):
        for k, v in src.items():
            if k in dst:
                dst[k] = merge_json(dst[k], v)
            else:
                dst[k] = v
        return dst
    if isinstance(dst, list) and isinstance(src, list):
        out = list(dst)
        for i, v in enumerate(src):
            if i < len(out):
                out[i] = merge_json(out[i], v)
            else:
                out.append(v)
        return out
    if isinstance(dst, bool):
        return bool(src)
    return src


def subset(full, part):
    """`full` reduced to the keys and list lengths `part` has (the fields an N64 save holds)."""
    if isinstance(part, dict):
        return {k: subset(full.get(k), v) if isinstance(full, dict) else None for k, v in part.items()}
    if isinstance(part, list):
        full = full if isinstance(full, list) else []
        return [subset(full[i] if i < len(full) else None, v) for i, v in enumerate(part)]
    if isinstance(full, bool):
        return int(full)
    return full
