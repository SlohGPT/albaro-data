"""Our turbulence index: Ellrod-type TI1 = vertical wind shear x horizontal deformation (units 1e-7 s^-2).

Computed on the native 0.25 deg grid, then max-pooled to the output grid (cell value = max over the native points
inside the cell and its edge, i.e. a (s+1)x(s+1) window centred on the cell centre, s = cell / 0.25 deg).
"""
import numpy as np
from .gfs import FETCH_LEVELS, OUT_LEVELS

R_EARTH = 6371000.0
NATIVE_DEG = 0.25
LAT = np.linspace(-90, 90, 721, dtype=np.float64)


def ti1(fields):
    """fields: {(var, hPa): array 721x1440, south->north, lon 0..359.75}. Returns {hPa: TI1 array (same grid)} for OUT_LEVELS."""
    lat = np.radians(LAT)
    cos = np.maximum(np.cos(lat), np.cos(np.radians(85.0)))[:, None]      # keep the metric finite at the poles
    dx = R_EARTH * cos * np.radians(NATIVE_DEG)
    dy = R_EARTH * np.radians(NATIVE_DEG)
    out = {}
    levels = sorted(FETCH_LEVELS, reverse=True)                              # 450 .. 150 (low altitude first)
    for k in range(1, len(levels) - 1):
        L, below, above = levels[k], levels[k - 1], levels[k + 1]
        if L not in OUT_LEVELS:
            continue
        u, v = fields[("UGRD", L)], fields[("VGRD", L)]
        dz = fields[("HGT", above)] - fields[("HGT", below)]
        vws = np.hypot(fields[("UGRD", above)] - fields[("UGRD", below)], fields[("VGRD", above)] - fields[("VGRD", below)]) / dz
        dudx = (np.roll(u, -1, 1) - np.roll(u, 1, 1)) / (2 * dx)
        dvdx = (np.roll(v, -1, 1) - np.roll(v, 1, 1)) / (2 * dx)
        dudy = np.gradient(u, axis=0) / dy
        dvdy = np.gradient(v, axis=0) / dy
        defo = np.hypot(dudx - dvdy, dvdx + dudy)
        out[L] = (vws * defo * 1e7).astype(np.float32)
    return out


def pool(a, res_deg):
    """Max-pool a native array (721x1440, lat -90..90 south->north, lon 0..359.75) to cells of res_deg.
    Result: rows south->north, columns from lon -180 eastwards; shape (180/res, 360/res)."""
    s = int(round(res_deg / NATIVE_DEG))
    a = np.nan_to_num(a, nan=0.0)
    a = np.roll(a, -720, axis=1)                                           # column 0 = lon -180
    nrow, ncol = int(180 / res_deg), int(360 / res_deg)
    ap = np.concatenate([a, a[:, :1]], axis=1)                              # wrap east-west: cell j spans columns s*j .. s*j+s
    out = np.full((nrow, ncol), -np.inf, dtype=np.float32)
    for dy in range(s + 1):
        rows = slice(dy, dy + s * nrow, s)
        for dx in range(s + 1):
            cols = slice(dx, dx + s * ncol, s)
            out = np.maximum(out, ap[rows, cols])
    return out


def quantise(a, scale):
    return np.clip(np.rint(a * scale), 0, 255).astype(np.uint8)
