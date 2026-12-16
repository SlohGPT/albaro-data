"""Calibrate the four turbulence categories (calm / light / moderate / severe) against pilot reports (PIREPs).

  python calibration/calibrate.py fetch   --cache DIR     download GFS (analysis and +24/+72/+120 h forecasts) for the dates below
  python calibration/calibrate.py analyze --cache DIR     verify, choose cut points, write cutpoints.json and report.txt

Truth: US pilot reports from the Iowa Environmental Mesonet archive (public, no key). Event = moderate or worse
(MOD, MOD-SEV, SEV, EXTM); non-event = NEG or LGT. LGT-MOD and reports without an intensity are dropped.
Forecast: the index exactly as the job ships it (1 deg cells, each the max of the 5x5 native 0.25 deg points that cover the
cell), read at the cell that contains the report, at the nearest GFS step (3 h) within +-1.5 h. `fetch` stores the 0.5 deg
version; 2x2 of those cells is exactly the 1 deg cell, so both grids can be tested from one download.
"""
import argparse, csv, datetime as dt, io, json, math, os, sys
from concurrent.futures import ThreadPoolExecutor
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from albaro_forecast import gfs, index, net

DATES = ["20260114", "20260211", "20260310", "20260415", "20260513", "20260610",
         "20260715", "20260812", "20260916", "20261014", "20261111", "20261209"]
LEAD_DATES = DATES[::2]                      # six dates get the longer leads
SLOTS = [12, 15, 18, 21]                     # valid hours (UTC) tested each day: US daytime traffic
LEADS = [0, 24, 72, 120]
RES = 1.0          # grid the app ships (cache is 0.5 deg, see `grid_from_cache`)
CACHE_RES = 0.5
MOG = {"MOD", "MOD-SEV", "SEV", "EXTM"}
NON = {"NEG", "LGT", "SMOOTH"}


def run_for(date, slot, lead):
    """(day, cyc, fh) of the GFS file valid at date/slot, lead hours ahead."""
    valid = dt.datetime.strptime(date, "%Y%m%d").replace(hour=slot, tzinfo=dt.timezone.utc)
    init = valid - dt.timedelta(hours=lead)
    cyc = init.hour - init.hour % 6
    init = init.replace(hour=cyc)
    return init.strftime("%Y%m%d"), "%02d" % cyc, int((valid - init).total_seconds() // 3600)


def cache_path(cache, day, cyc, fh):
    return os.path.join(cache, "p_%s%s_f%03d.npy" % (day, cyc, fh))


def fetch(cache):
    os.makedirs(cache, exist_ok=True)
    todo = set()
    for d in DATES:
        for s in SLOTS:
            todo.add(run_for(d, s, 0))
    for d in LEAD_DATES:
        for s in SLOTS:
            for L in LEADS[1:]:
                todo.add(run_for(d, s, L))
    todo = sorted(x for x in todo if not os.path.exists(cache_path(cache, *x)))
    print("files to fetch:", len(todo), flush=True)
    with ThreadPoolExecutor(24) as inner, ThreadPoolExecutor(5) as outer:
        def one(x):
            f, _ = gfs.fetch_fields(*x, pool=inner)
            T = index.ti1(f)
            arr = np.stack([index.pool(T[L], CACHE_RES) for L in gfs.OUT_LEVELS])
            np.save(cache_path(cache, *x), arr)
            print("  ", x, flush=True)
        list(outer.map(one, todo))
    print("bytes", net.BYTES, flush=True)


def pireps(cache, date):
    f = os.path.join(cache, "pirep_%s.csv" % date)
    if not os.path.exists(f):
        d0 = dt.datetime.strptime(date, "%Y%m%d")
        u = ("https://mesonet.agron.iastate.edu/cgi-bin/request/gis/pireps.py?sts=%s&ets=%s&fmt=csv"
             % (d0.strftime("%Y-%m-%dT00:00:00Z"), (d0 + dt.timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")))
        open(f, "wb").write(net.get(u))
    out = []
    for r in csv.DictReader(io.StringIO(open(f, encoding="utf-8", errors="replace").read())):
        tb = (r["TURBULENCE"] or "").upper()
        toks = tb.replace("/", " ").split()
        inten = next((t for t in toks if t in MOG or t in NON or t == "LGT-MOD"), None)
        if inten is None or inten == "LGT-MOD":
            continue
        try:
            fl = float(r["FL"]) / 100.0
            lat, lon = float(r["LAT"]), float(r["LON"])
            t = dt.datetime.strptime(r["VALID"], "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc)
        except (ValueError, TypeError):
            continue
        if not (220 <= fl <= 410) or not (15 < lat < 72) or not (-170 < lon < -50):
            continue
        out.append({"t": t, "fl": fl, "lat": lat, "lon": lon, "event": 1 if inten in MOG else 0, "tb": inten})
    return out


def fl_to_level_index(fl):
    h_m = fl * 100 * 0.3048
    p = 1013.25 * (1 - h_m / 44330.77) ** (1 / 0.190263)
    return min(range(len(gfs.OUT_LEVELS)), key=lambda i: abs(math.log(p / gfs.OUT_LEVELS[i])))


def grid_from_cache(cache, key, res=RES):
    a = np.load(cache_path(cache, *key))
    f = int(round(res / CACHE_RES))
    if f > 1:
        n, r, c = a.shape
        a = a.reshape(n, r // f, f, c // f, f).max(axis=(2, 4))
    return a


def cell(lat, lon, res=RES):
    return int((lat + 90) / res), int(((lon + 180) % 360) / res)


def collect(cache, lead):
    """rows (score, event, level index, fl, tb) of reports matched with the forecast of the given lead."""
    rows = []
    dates = DATES if lead == 0 else LEAD_DATES
    for d in dates:
        P = pireps(cache, d)
        for s in SLOTS:
            valid = dt.datetime.strptime(d, "%Y%m%d").replace(hour=s, tzinfo=dt.timezone.utc)
            arr = grid_from_cache(cache, run_for(d, s, lead))
            for p in P:
                if abs((p["t"] - valid).total_seconds()) > 5400:
                    continue
                li = fl_to_level_index(p["fl"])
                i, j = cell(p["lat"], p["lon"])
                rows.append((float(arr[li, i, j]), p["event"], li, p["fl"], p["tb"], d))
    return rows


def auc(s, y):
    s, y = np.asarray(s), np.asarray(y)
    u, inv, cnt = np.unique(s, return_inverse=True, return_counts=True)
    cs = np.cumsum(cnt)
    r = ((cs - cnt + 1 + cs) / 2)[inv]
    n1 = y.sum(); n0 = len(y) - n1
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def boot_auc(s, y, groups, n=300, seed=1):
    """95% interval by resampling whole days (reports of a day are not independent)."""
    rng = np.random.default_rng(seed)
    g = np.asarray(groups); days = np.unique(g); out = []
    idx = {d: np.where(g == d)[0] for d in days}
    for _ in range(n):
        pick = rng.choice(days, len(days))
        ii = np.concatenate([idx[d] for d in pick])
        if 0 < y[ii].sum() < len(ii):
            out.append(auc(s[ii], y[ii]))
    return float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def top_quartile(s, y):
    return float(y[s >= np.percentile(s, 75)].sum() / y.sum())


def choose_cuts(s, y):
    """Cut points by the share of moderate-or-worse reports that fall at or above them (probability of detection):
    light 85 %, moderate 50 %, severe 15 %. Reports are biased towards bumps, so absolute hit rates are not used."""
    pos = np.sort(s[y == 1])
    cuts = {}
    for name, pod in (("light", 0.85), ("moderate", 0.50), ("severe", 0.15)):
        cuts[name] = round(float(np.quantile(pos, 1 - pod)) * 2) / 2      # whole steps of the stored byte (scale 2)
    return cuts


def table(s, y, thr, out):
    out.append("  %7s %6s %6s %6s %6s | %5s %7s" % ("cut", "hit", "miss", "falseA", "corrN", "POD", "falseA%"))
    for t in thr:
        f = s >= t
        h = int((f & (y == 1)).sum()); m = int((~f & (y == 1)).sum()); fa = int((f & (y == 0)).sum()); cn = int((~f & (y == 0)).sum())
        out.append("  %7.1f %6d %6d %6d %6d | %4.0f%% %6.0f%%" % (t, h, m, fa, cn, 100 * h / max(1, h + m), 100 * fa / max(1, h + fa)))


def analyze(cache):
    out = []
    P = lambda *a: out.append(" ".join(str(x) for x in a))
    R0 = collect(cache, 0)
    s = np.array([r[0] for r in R0]); y = np.array([r[1] for r in R0]); li = np.array([r[2] for r in R0]); fl = np.array([r[3] for r in R0]); dd = np.array([r[5] for r in R0])
    P("CALIBRATION (analysis, lead 0): %d reports on %d dates, %d moderate-or-worse (%.0f%%)" % (len(y), len(set(dd)), y.sum(), 100 * y.mean()))
    cruise = (fl >= 285) & (fl <= 405)
    for lab, m in (("FL285-405 (as in the data test)", cruise), ("FL220-410 (all levels)", np.ones(len(y), bool))):
        lo, hi = boot_auc(s[m], y[m], dd[m])
        P("  %s: n=%d, AUC %.3f (95%% %.3f-%.3f), top quartile holds %.0f%% of moderate+ (random 25%%)" % (lab, m.sum(), auc(s[m], y[m]), lo, hi, 100 * top_quartile(s[m], y[m])))
    P("  by level:")
    for k, L in enumerate(gfs.OUT_LEVELS):
        m = li == k
        if m.sum() > 50 and 0 < y[m].sum() < m.sum():
            P("    %d hPa (FL%d): n=%d, moderate+ %.0f%%, AUC %.3f, median index of events %.1f vs others %.1f" % (L, round(np.median(fl[m])), m.sum(), 100 * y[m].mean(), auc(s[m], y[m]), np.median(s[m][y[m] == 1]), np.median(s[m][y[m] == 0])))
    P("  by season (months):")
    for mo in sorted({d[4:6] for d in dd}):
        m = np.array([d[4:6] == mo for d in dd])
        if 0 < y[m].sum() < m.sum():
            P("    %s: n=%d, AUC %.3f" % (mo, m.sum(), auc(s[m], y[m])))
    cuts = choose_cuts(s, y)
    P("\nCUT POINTS (index units, 1e-7 s-2): %s" % json.dumps({k: round(v, 1) for k, v in cuts.items()}))
    P("  rule: share of moderate-or-worse reports at or above the cut = 85% (light), 50% (moderate), 15% (severe)")
    table(s, y, [cuts["light"], cuts["moderate"], cuts["severe"]], out)
    sev = np.array([r[4] in ("SEV", "MOD-SEV", "EXTM") for r in R0])
    P("  reports of severe (SEV/MOD-SEV/EXTM): %d; share at or above the 'severe' cut: %.0f%%; above 'moderate' cut: %.0f%%" % (sev.sum(), 100 * (s[sev] >= cuts["severe"]).mean() if sev.sum() else float("nan"), 100 * (s[sev] >= cuts["moderate"]).mean() if sev.sum() else float("nan")))
    P("  category of each report group (share of reports in calm / light / moderate / severe):")
    cat = np.digitize(s, [cuts["light"], cuts["moderate"], cuts["severe"]])
    for lab, m in (("moderate+ reports", y == 1), ("smooth/light reports", y == 0)):
        P("    %-20s %s" % (lab, " / ".join("%.0f%%" % (100 * (cat[m] == c).mean()) for c in range(4))))
    # lead time
    P("\nSKILL BY LEAD (same reports, forecast issued `lead` hours before): index read at the same cut points")
    P("  lead   n   events   AUC (95% days-bootstrap)   top-quartile   POD at light / moderate / severe cut")
    lead_rows = {}
    for lead in LEADS:
        R = collect(cache, lead)
        S_ = np.array([r[0] for r in R]); Y_ = np.array([r[1] for r in R]); F_ = np.array([r[3] for r in R]); D_ = np.array([r[5] for r in R])
        m = (F_ >= 285) & (F_ <= 405)
        lo, hi = boot_auc(S_[m], Y_[m], D_[m])
        pod = [100 * (S_[m][Y_[m] == 1] >= cuts[k]).mean() for k in ("light", "moderate", "severe")]
        lead_rows[lead] = {"n": int(m.sum()), "auc": auc(S_[m], Y_[m]), "lo": lo, "hi": hi}
        P("  +%3dh %5d %6d   %.3f (%.3f-%.3f)          %3.0f%%          %2.0f%% / %2.0f%% / %2.0f%%" % (lead, m.sum(), Y_[m].sum(), lead_rows[lead]["auc"], lo, hi, 100 * top_quartile(S_[m], Y_[m]), *pod))
    # same dates only for lead 0 (fair comparison)
    R = [r for r in R0 if r[5] in LEAD_DATES and 285 <= r[3] <= 405]
    P("  (lead +0 on the six dates that have all leads: AUC %.3f, n=%d)" % (auc(np.array([r[0] for r in R]), np.array([r[1] for r in R])), len(R)))
    json.dump({"cutPoints": {k: round(v, 1) for k, v in cuts.items()},
               "rule": "share of moderate-or-worse pilot reports at or above the cut: light 85%, moderate 50%, severe 15%",
               "reports": int(len(y)), "dates": sorted(set(dd)), "auc": round(auc(s[cruise], y[cruise]), 3),
               "aucByLead": {str(k): round(v["auc"], 3) for k, v in lead_rows.items()}},
              open(os.path.join(HERE, "cutpoints.json"), "w"), indent=1)
    open(os.path.join(HERE, "report.txt"), "w").write("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["fetch", "analyze"])
    ap.add_argument("--cache", required=True)
    a = ap.parse_args()
    fetch(a.cache) if a.cmd == "fetch" else analyze(a.cache)
