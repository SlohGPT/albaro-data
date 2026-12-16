"""One forecast run: download one GFS cycle, compute the index, write static tiles and the manifest.

  python -m albaro_forecast.run --out site [--prev old-site] [--cycle auto|YYYYMMDDHH]

Writes  <out>/manifest.json            latest run (what the app fetches first)
        <out>/runs/<id>/manifest.json  the same run on its own
        <out>/runs/<id>/tiles/*.bin
and, when --prev is given, copies the run that was latest there into <out>/runs/ so the app can fall back one cycle.
"""
import argparse, datetime as dt, json, math, os, shutil, sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from . import INDEX_VERSION, gfs, index, net, tiles

HERE = os.path.dirname(os.path.abspath(__file__))
ATTRIBUTION = ("Turbulence index computed by Albaro from NOAA GFS model data. "
               "Not endorsed by NOAA. Not an official forecast. Not for flight planning or operations.")
DEFAULT_CUTS = os.path.join(HERE, "..", "calibration", "cutpoints.json")


def parse_hours(spec):
    a, rest = spec.split("-")
    b, step = rest.split("/")
    return list(range(int(a), int(b) + 1, int(step)))


def flight_level(hpa):
    """ICAO standard atmosphere: pressure altitude in hundreds of feet."""
    h_m = 44330.77 * (1 - (hpa / 1013.25) ** 0.190263)
    return int(round(h_m / 0.3048 / 100))


def build_cubes(day, cyc, hours, res, scale, workers, log):
    """Returns uint8 array [hour][level][row][col] on the global grid, and download stats."""
    nrow, ncol = int(180 / res), int(360 / res)
    cube = np.zeros((len(hours), len(gfs.OUT_LEVELS), nrow, ncol), dtype=np.uint8)
    dl = {"bytes": 0}
    t0 = time.time()
    with ThreadPoolExecutor(24) as inner, ThreadPoolExecutor(workers) as outer:
        def one(k):
            fields, nbytes = gfs.fetch_fields(day, cyc, hours[k], pool=inner)
            T = index.ti1(fields)
            for li, L in enumerate(gfs.OUT_LEVELS):
                cube[k, li] = index.quantise(index.pool(T[L], res), scale)
            dl["bytes"] += nbytes
            log("  f%03d done (%.0fs)" % (hours[k], time.time() - t0))
        list(outer.map(one, range(len(hours))))
    return cube, dl["bytes"]


def write_run(cube, run_dir, hours, tile_deg, res, only=None, delta=True):
    os.makedirs(os.path.join(run_dir, "tiles"), exist_ok=True)
    per = int(tile_deg * res)
    step = hours[1] - hours[0] if len(hours) > 1 else 3
    total = 0
    n = 0
    for south, west in tiles.tile_origins(tile_deg):
        name = tiles.tile_name(south, west)
        if only and name not in only:
            continue
        r0, c0 = int((south + 90) * res), int((west + 180) * res)
        for k, a, b in tiles.blocks(len(hours)):
            data = tiles.encode_tile(cube[a:b, :, r0:r0 + per, c0:c0 + per], south, west, tile_deg, int(res), hours[a], step, delta)
            with open(os.path.join(run_dir, "tiles", tiles.tile_name(south, west, k) + ".bin"), "wb") as f:
                f.write(data)
            total += len(data)
            n += 1
    return n, total


def manifest_for(run_id, run_time, hours, res, tile_deg, scale, cuts, n_tiles, tile_bytes, generated):
    return {
        "schema": 1,
        "indexVersion": INDEX_VERSION,
        "run": {"id": run_id, "time": run_time.strftime("%Y-%m-%dT%H:%M:%SZ"), "generated": generated.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "model": "NOAA GFS 0.25 degree",
        "index": {"name": "albaro-ti1", "unit": "1e-7 s-2", "scale": scale, "note": "byte = round(index * scale), clipped to 255"},
        "grid": {"cellDeg": res, "tileDeg": tile_deg, "cellsPerTile": int(tile_deg / res), "latMin": -90, "lonMin": -180,
                 "rowOrder": "south-to-north", "colOrder": "west-to-east"},
        "hours": {"first": hours[0], "last": hours[-1], "step": hours[1] - hours[0] if len(hours) > 1 else 3, "count": len(hours)},
        "levels": [{"hPa": L, "fl": flight_level(L)} for L in gfs.OUT_LEVELS],
        "cutPoints": cuts["cutPoints"],
        "cutPointsByte": {k: int(math.ceil(v * scale - 1e-9)) for k, v in cuts["cutPoints"].items()},
        "categories": ["calm", "light", "moderate", "severe"],
        "confidence": {"highUntilHour": 48, "mediumUntilHour": 72},
        "tiles": {"count": n_tiles, "bytes": tile_bytes, "path": "tiles/{name}_{block}.bin", "blockSteps": tiles.BLOCK_STEPS},
        "attribution": ATTRIBUTION,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--prev", help="previous site directory (to keep one earlier run)")
    ap.add_argument("--cycle", default="auto", help="auto or YYYYMMDDHH (UTC)")
    ap.add_argument("--hours", default="0-120/3")
    ap.add_argument("--res", type=float, default=1.0)
    ap.add_argument("--tile", type=int, default=30)
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--cuts", default=DEFAULT_CUTS)
    ap.add_argument("--only-tiles", default="", help="comma list of tile names (fixtures)")
    ap.add_argument("--no-delta", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--wait-minutes", type=int, default=0, help="with --cycle auto: wait this long for the expected cycle to land")
    ap.add_argument("--force", action="store_true", help="publish even if this run is already the latest in --prev")
    a = ap.parse_args(argv)
    log = lambda s: print(s, flush=True)
    t_start = time.time()
    if a.cycle == "auto":
        now_fn = lambda: dt.datetime.now(dt.timezone.utc)
        last = parse_hours(a.hours)[-1]
        c = gfs.wait_for_cycle(now_fn, last, a.wait_minutes, log) if a.wait_minutes else gfs.latest_cycle(now_fn(), last_hour=last)
        if not c:
            log("no complete GFS cycle found"); return 2
        day, cyc = c
    else:
        day, cyc = a.cycle[:8], a.cycle[8:10]
    run_id = "%s_%s" % (day, cyc)
    run_time = dt.datetime.strptime(day + cyc, "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
    prev_manifest = None
    if a.prev and os.path.exists(os.path.join(a.prev, "manifest.json")):
        prev_manifest = json.load(open(os.path.join(a.prev, "manifest.json")))
        if prev_manifest["run"]["id"] == run_id and not a.force:
            log("run %s is already published, nothing to do" % run_id); return 3
    log("run %s" % run_id)
    hours = parse_hours(a.hours)
    cuts = json.load(open(a.cuts))
    cube, nbytes = build_cubes(day, cyc, hours, a.res, a.scale, a.workers, log)
    t_compute = time.time() - t_start
    res_per_deg = int(round(1 / a.res))
    run_dir = os.path.join(a.out, "runs", run_id)
    if os.path.exists(run_dir):
        shutil.rmtree(run_dir)
    only = set(x for x in a.only_tiles.split(",") if x)
    n_tiles, tile_bytes = write_run(cube, run_dir, hours, a.tile, res_per_deg, only, delta=not a.no_delta)
    now = dt.datetime.now(dt.timezone.utc)
    man = manifest_for(run_id, run_time, hours, a.res, a.tile, a.scale, cuts, n_tiles, tile_bytes, now)
    man["path"] = "runs/%s/" % run_id
    json.dump(man, open(os.path.join(run_dir, "manifest.json"), "w"), indent=1)
    # keep exactly one earlier run, for fallback
    root = dict(man)
    keep = {run_id}
    if prev_manifest:
        pid = prev_manifest["run"]["id"]
        if pid != run_id:
            src = os.path.join(a.prev, "runs", pid)
            dst = os.path.join(a.out, "runs", pid)
            if os.path.isdir(src) and os.path.abspath(src) != os.path.abspath(dst):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            if os.path.isdir(dst):
                keep.add(pid)
                root["previous"] = {"id": pid, "path": "runs/%s/" % pid, "time": prev_manifest["run"]["time"]}
    for d in os.listdir(os.path.join(a.out, "runs")):
        if d not in keep:
            shutil.rmtree(os.path.join(a.out, "runs", d))
    json.dump(root, open(os.path.join(a.out, "manifest.json"), "w"), indent=1)
    log("done: run %s, %d tiles, %.1f MB tiles, downloaded %.0f MB in %d requests, compute %.0fs, total %.0fs"
        % (run_id, n_tiles, tile_bytes / 1e6, nbytes / 1e6, net.BYTES["requests"], t_compute, time.time() - t_start))
    return 0


if __name__ == "__main__":
    sys.exit(main())
