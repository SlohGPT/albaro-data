"""Tile files and the manifest. Format is documented in docs/spec/03-forecast-data.md.

One file = one region tile x one block of consecutive forecast steps (BLOCK_STEPS steps, the last block may be shorter).
Tile file (little-endian):
  0  4  magic "ALBT"
  4  1  format version (1)
  5  1  flags: bit0 = west->east delta filter applied to every row
  6  1  number of levels
  7  1  number of hours
  8  2  i16 south edge (deg)
  10 2  i16 west edge (deg)
  12 1  height (deg)
  13 1  width (deg)
  14 1  cells per degree
  15 1  reserved (0)
  16 4  u32 size of the uncompressed payload
  20 2  u16 forecast hour of the first step in this file
  22 2  u16 hours between steps (3)
  24 .. raw DEFLATE (RFC 1951, no zlib header) of the payload
Payload: [hour][level][row south->north][column west->east], one byte per cell = round(index * scale), clipped 0..255.
"""
import struct, zlib
import numpy as np

MAGIC = b"ALBT"
FORMAT = 1
HEADER = struct.Struct("<4sBBBBhhBBBBIHH")
assert HEADER.size == 24
BLOCK_STEPS = 8


def tile_name(south, west, block=None):
    n = "%s%02d%s%03d" % ("n" if south >= 0 else "s", abs(south), "e" if west >= 0 else "w", abs(west))
    return n if block is None else "%s_%d" % (n, block)


def blocks(n_steps):
    """[(block index, first step, last step + 1)]"""
    return [(k, s, min(s + BLOCK_STEPS, n_steps)) for k, s in enumerate(range(0, n_steps, BLOCK_STEPS))]


def tile_origins(tile_deg):
    return [(s, w) for s in range(-90, 90, tile_deg) for w in range(-180, 180, tile_deg)]


def delta_encode(a):
    d = a.copy()
    d[..., 1:] = (a[..., 1:].astype(np.int16) - a[..., :-1].astype(np.int16)).astype(np.uint8)
    return d


def delta_decode(d):
    return np.cumsum(d.astype(np.uint16), axis=-1).astype(np.uint8)


def deflate(raw, level=9):
    c = zlib.compressobj(level, zlib.DEFLATED, -15)
    return c.compress(raw) + c.flush()


def encode_tile(cube, south, west, tile_deg, res_per_deg, first_hour, step_hours, delta=True):
    """cube: uint8 array [hour][level][row][col] for this tile and block."""
    nh, nl, rows, cols = cube.shape
    assert rows == cols == tile_deg * res_per_deg
    body = delta_encode(cube) if delta else cube
    raw = np.ascontiguousarray(body).tobytes()
    head = HEADER.pack(MAGIC, FORMAT, 1 if delta else 0, nl, nh, south, west, tile_deg, tile_deg, res_per_deg, 0, len(raw), first_hour, step_hours)
    return head + deflate(raw)


def decode_tile(data):
    """Returns (cube [hour][level][row][col] uint8, dict of header fields). Reference implementation for tests."""
    magic, ver, flags, nl, nh, south, west, h, w, res, _, size, first, step = HEADER.unpack_from(data)
    if magic != MAGIC or ver != FORMAT:
        raise ValueError("not an Albaro tile")
    raw = zlib.decompress(data[HEADER.size:], -15)
    assert len(raw) == size
    cube = np.frombuffer(raw, dtype=np.uint8).reshape(nh, nl, h * res, w * res)
    if flags & 1:
        cube = delta_decode(cube)
    return cube, {"south": south, "west": west, "height": h, "width": w, "res": res, "levels": nl, "hours": nh, "firstHour": first, "stepHours": step}
