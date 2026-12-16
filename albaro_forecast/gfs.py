"""NOAA GFS 0.25 deg on AWS Open Data (bucket noaa-gfs-bdp-pds): list, byte-range fetch, decode.

Only the messages we need are downloaded: the .idx file gives byte offsets, then one HTTP Range request per
contiguous group of messages. No signing, no key.
"""
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from . import net

BUCKET = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
VARS = ("HGT", "UGRD", "VGRD")
# Pressure levels fetched. The index at a level needs the level above and below, so 450..150 gives 400..200.
FETCH_LEVELS = (450, 400, 350, 300, 250, 200, 150)
OUT_LEVELS = (400, 350, 300, 250, 200)


def key(day, cyc, fh):
    """day 'YYYYMMDD', cyc 'HH', fh int hours."""
    return "gfs.%s/%s/atmos/gfs.t%sz.pgrb2.0p25.f%03d" % (day, cyc, cyc, fh)


def url(day, cyc, fh, ext=""):
    return "%s/%s%s" % (BUCKET, key(day, cyc, fh), ext)


def available(day, cyc, fh):
    """True when the .idx of that file exists (the file is complete once its idx is there)."""
    return net.get(url(day, cyc, fh, ".idx"), allow_404=True, tries=2) is not None


def parse_idx(text):
    rows = []
    for line in text.strip().splitlines():
        p = line.split(":")
        rows.append({"n": int(p[0]), "off": int(p[1]), "var": p[3], "level": p[4], "fcst": p[5]})
    return rows


def wanted(rows):
    """[(row_index, var, hPa)] for the messages we need, in file order."""
    out = []
    for i, r in enumerate(rows):
        if r["var"] in VARS and r["level"].endswith(" mb"):
            try:
                hpa = int(r["level"].split()[0])
            except ValueError:
                continue
            if hpa in FETCH_LEVELS:
                out.append((i, r["var"], hpa))
    return out


def fetch_fields(day, cyc, fh, pool=None):
    """Download and decode one forecast hour. Returns (dict {(var, hPa): float32 array 721x1440 south->north,
    lon 0..359.75}, bytes downloaded). pool: optional ThreadPoolExecutor to run the range requests in parallel."""
    import pygrib
    idx = net.get(url(day, cyc, fh, ".idx")).decode()
    rows = parse_idx(idx)
    want = wanted(rows)
    if len(want) != len(VARS) * len(FETCH_LEVELS):
        raise RuntimeError("idx for %s has %d of %d wanted messages" % (key(day, cyc, fh), len(want), len(VARS) * len(FETCH_LEVELS)))
    # merge messages that sit next to each other in the file
    groups = []
    for i, var, hpa in want:
        start = rows[i]["off"]
        end = rows[i + 1]["off"] - 1
        if groups and groups[-1]["end"] + 1 == start:
            groups[-1]["end"] = end
            groups[-1]["msgs"].append((i, var, hpa, start, end))
        else:
            groups.append({"start": start, "end": end, "msgs": [(i, var, hpa, start, end)]})
    out = {}
    nbytes = 0
    get = lambda g: net.get(url(day, cyc, fh), rng=(g["start"], g["end"]))
    blobs = list(pool.map(get, groups)) if pool else [get(g) for g in groups]
    for g, blob in zip(groups, blobs):
        nbytes += len(blob)
        for i, var, hpa, s, e in g["msgs"]:
            m = pygrib.fromstring(blob[s - g["start"]: e - g["start"] + 1])
            if m["jScansPositively"] != 0 or m["Ni"] != 1440 or m["Nj"] != 721:
                raise RuntimeError("unexpected grid layout")
            a = np.ma.filled(m.values.astype(np.float32), np.nan)
            out[(var, hpa)] = a[::-1]          # file is north->south; we use south->north
    return out, nbytes


def latest_cycle(now_utc, last_hour=120, max_back=6):
    """Newest cycle whose last forecast file (f120) is already posted. Returns (day, cyc) or None."""
    import datetime as dt
    t = now_utc.replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=t.hour - t.hour % 6)
    for _ in range(max_back):
        day, cyc = t.strftime("%Y%m%d"), t.strftime("%H")
        if available(day, cyc, last_hour):
            return day, cyc
        t -= dt.timedelta(hours=6)
    return None


def expected_cycle(now_utc, delay_hours=3.5):
    """The newest cycle that should be complete by now: the one that started `delay_hours` ago or earlier."""
    import datetime as dt
    t = (now_utc - dt.timedelta(hours=delay_hours)).replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=t.hour - t.hour % 6)
    return t.strftime("%Y%m%d"), t.strftime("%H")


def wait_for_cycle(now_fn, last_hour, wait_minutes, log=print):
    """Wait (polling once a minute) up to wait_minutes for the expected cycle to be complete; else take the newest complete one."""
    import time
    day, cyc = expected_cycle(now_fn())
    deadline = time.time() + wait_minutes * 60
    while True:
        if available(day, cyc, last_hour):
            return day, cyc
        if time.time() >= deadline:
            break
        log("cycle %s%s not complete yet, waiting" % (day, cyc))
        time.sleep(60)
    return latest_cycle(now_fn(), last_hour=last_hour)
