# 03 · Forecast data and the ForecastKit engine

2026-12-16. Built and measured the same day. Why this data and what its limits are: ASO journal 32 `r2-data-test.md`. What was built and found: `../journal/02-forecast-data.md`.

## What it is, in six lines
1. A job (Python, `forecast/`) reads one NOAA GFS run (0.25 degree winds and heights at 450 to 150 hPa) from AWS Open Data by byte range, computes **our own** turbulence index (Ellrod-type TI1: vertical wind shear times deformation), and writes static tile files.
2. Four runs a day. GitHub Actions in a public repo does it for free and publishes the files on GitHub Pages. No server, no keys, no accounts in the app.
3. The phone never talks to NOAA. It fetches `manifest.json` and only the tile files its route crosses (about 60 to 170 KB per route).
4. **ForecastKit** (`app/Packages/ForecastKit`, pure Swift, no dependencies) decodes the tiles, walks the great circle, and returns a route profile with categories calm, light, moderate, severe.
5. Skill is modest and honest: AUC 0.71 against pilot reports at analysis time, 0.72 at +24 h, 0.67 at +72 h, 0.63 at +120 h. The edge over rivals is the app, not a better forecast.
6. Cost: EUR 0 (public repo, free Actions minutes, Pages).

## Data pipeline (`forecast/albaro_forecast/`)

| Step | What |
|---|---|
| Source | `https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.YYYYMMDD/HH/atmos/gfs.tHHz.pgrb2.0p25.fFFF` and its `.idx`. Public, no signing. Only `HGT`, `UGRD`, `VGRD` at 450, 400, 350, 300, 250, 200, 150 hPa are downloaded (HTTP Range per message group, 14 requests per forecast hour, about 13 MB). |
| Hours | every 3 h from +0 to +120 (41 steps). |
| Index | per level L in 400, 350, 300, 250, 200 hPa: `TI1 = VWS x DEF x 1e7`. VWS = wind-vector difference between the levels above and below, divided by their height difference. DEF = sqrt((du/dx - dv/dy)^2 + (dv/dx + du/dy)^2) from central differences on the 0.25 degree grid (metric factor clamped at 85 degrees latitude). Unit: 1e-7 s-2. TI2 was tested and is no better. |
| Grid | max over the native points covering each **1 degree** cell (5 x 5 points, edges shared with the neighbour cell), then `byte = clip(round(TI1 x 2), 0, 255)`. Range 0 to 127.5 in steps of 0.5. |
| Levels (storage order) | index 0..4 = 400 hPa (FL236), 350 (FL266), 300 (FL301), 250 (FL340), 200 (FL386). Cruise = FL300 to FL390 = levels 2, 3, 4. Levels 0 and 1 stand in for climb and descent (coarse; low-level and convective bumps are not covered). |
| Attribution | The index is ours. It is derived from public-domain NOAA data. Never use NOAA or NWS names or logos as endorsement. |

Why 1 degree: skill and size measured on the same 7,387 pilot reports (cruise levels, 12 dates):

| Cell | AUC at analysis | AUC at +72 h | Run size (all tiles) | Route check (JFK to LAX / SYD to LAX) |
|---|---|---|---|---|
| 0.5 degree | 0.704 | 0.656 | 22.1 MB | about 90 KB / 190 KB (15 degree tiles) |
| **1 degree (chosen)** | **0.712** | **0.673** | **6.6 MB** | **54 KB / 148 KB (30 degree tiles)** |
| 2 degrees | 0.713 | 0.682 | not built | not built |
| 0.25 degree | not tested | | about 88 MB (too big) | |

Coarser cells forgive the 10 to 50 km position error of pilot reports and the timing error of the model, so skill does not drop; 2 degrees is too coarse to show "over Nebraska" credibly.

## The site (what the job publishes)

```
manifest.json                         newest run (what the app fetches first, small)
runs/<id>/manifest.json               the same run on its own
runs/<id>/tiles/<name>_<block>.bin    tile files
runs/<previous id>/...                the run before it (fallback), same layout
```
`<id>` is the cycle time as `YYYYMMDD_HH` (UTC), e.g. `20261216_00`. Root manifest = run manifest plus `previous`. Exactly two runs are kept.

### manifest.json
```
schema            1 (an app that does not know the schema must stop using the data)
indexVersion      1 (changes when the index formula changes: cut points then change too)
run               { id, time (cycle, UTC, ISO 8601), generated }
model, index      { name "albaro-ti1", unit "1e-7 s-2", scale 2 }       byte = round(index x scale)
grid              { cellDeg 1.0, tileDeg 30, cellsPerTile 30, latMin -90, lonMin -180, rowOrder south-to-north, colOrder west-to-east }
hours             { first 0, last 120, step 3, count 41 }
levels            [ { hPa, fl } ] in storage order
cutPoints         { light 5.0, moderate 12.0, severe 32.5 }             index units
cutPointsByte     { light 10, moderate 24, severe 65 }                  category = highest cut with byte >= cut
categories        ["calm","light","moderate","severe"]
confidence        { highUntilHour 48, mediumUntilHour 72 }
tiles             { count, bytes, path "tiles/{name}_{block}.bin", blockSteps 8 }
attribution       the legal line for the About screen (see below)
path              "runs/<id>/"
previous          { id, path, time }   (root manifest only; absent on the very first run)
```

### Tile files
Region tile = 30 x 30 degrees (6 latitude bands by 12 longitude bands = 72 tiles), cut into **blocks** of 8 forecast steps (24 h): block 0 = hours 0 to 21, block 1 = 24 to 45, block 2 = 48 to 69, block 3 = 72 to 93, block 4 = 96 to 117, block 5 = hour 120 alone. 72 x 6 = 432 files per run.

Name: `<n|s><lat 2 digits><e|w><lon 3 digits>_<block>.bin` where lat and lon are the **south-west corner**: `n30w090_0.bin` covers 30 to 60 N, 90 to 60 W, hours 0 to 21. Latitudes -90..+60 step 30, longitudes -180..+150 step 30.

Binary layout, little-endian, 24-byte header then payload:
```
0   4  "ALBT"
4   1  format version = 1
5   1  flags: bit0 = west-to-east delta filter applied to every row
6   1  levels (5)
7   1  steps in this file (8, last block 1)
8   2  i16 south edge (degrees)
10  2  i16 west edge
12  1  height (degrees)   13  1  width (degrees)
14  1  cells per degree (1)
15  1  reserved
16  4  u32 size of the uncompressed payload
20  2  u16 forecast hour of the first step
22  2  u16 hours between steps (3)
24  .. raw DEFLATE (RFC 1951, no zlib header; Apple's COMPRESSION_ZLIB reads it) of the payload
```
Payload: `[step][level][row south to north][column west to east]`, one byte per cell. With the delta flag, each row stores `v[c] - v[c-1]` (mod 256) after its first byte; decode by a running sum.

A point's cell: `lon` wrapped to -180..<180, `lat` clamped below 90; tile origin = floor((coord - min) / 30) x 30 + min; row = floor(lat - south), col = floor(lon - west). The forecast step for a moment = round((time - run time) / 3 h); none outside 0 to 120 h (half a step of slack).

### Categories and cut points
`calm < 5.0 <= light < 12.0 <= moderate < 32.5 <= severe` in index units (byte 10, 24, 65). Calibration (`forecast/calibration/calibrate.py`, numbers saved in `report.txt` and `cutpoints.json`): pilot reports from the Iowa Environmental Mesonet PIREP archive on 12 days spread over 2026 (14 Jan, 11 Feb, 10 Mar, 15 Apr, 13 May, 10 Jun, 15 Jul, 12 Aug, 16 Sep, 14 Oct, 11 Nov, 9 Dec), valid hours 12, 15, 18, 21 UTC, 9,638 reports at FL220 to FL410, 2,411 of them moderate or worse. Event = MOD, MOD-SEV, SEV, EXTM; non-event = NEG, LGT, SMOOTH; LGT-MOD and no intensity dropped. Rule: the cut is where 85 % (light), 50 % (moderate), 15 % (severe) of moderate-or-worse reports lie at or above it. Reports are biased towards bumps (25 % moderate+ here, a few percent of real flying), so absolute hit rates are not used.

| Cut | Index | Reports of moderate+ at or above | Alerts that were not moderate+ |
|---|---|---|---|
| light | 5.0 | 86 % | 67 % |
| moderate | 12.0 | 49 % | 57 % |
| severe | 32.5 | 15 % | 40 % |

Across the globe at cruise levels about 70 % of cells are calm, 20 to 23 % light, 7 to 9 % moderate, 1 % severe (one run, December). Over 603 random routes (700 km to 14,000 km) the share of airborne time at light or worse averaged 37 %, moderate or worse 9.5 %, severe 0.8 %.

Skill by lead time (same cut points; cruise-level reports; 6 dates for the longer leads; 95 % interval by resampling days):

| Lead | AUC | Moderate+ reports at or above the moderate cut |
|---|---|---|
| analysis | 0.712 (0.667 to 0.750) | 46 % |
| +24 h | 0.719 (0.680 to 0.746) | 48 % |
| +72 h | 0.673 (0.625 to 0.714) | 39 % |
| +120 h | 0.633 (0.584 to 0.676) | 24 % |

Same-report comparison with NOAA's official GTG (ASO journal 32 r2, 1,264 reports, 30 hours): GTG 0.731, our index 0.717. The 12-day set above did not include GTG (its archive is not reachable), so "within 0.03 of GTG" rests on that earlier sample. Skill falls with lead, and long-lead fields are smoother, so fewer cells reach moderate or severe (the severe cut catches 14 % of moderate+ reports at +24 h and 2 % at +120 h).

### Confidence by lead time
Lead = hours between the model run and the time the aircraft is at that point. **high** up to 48 h, **medium** 48 to 72 h, **low** beyond 72 h (up to 120 h). The thresholds are in the manifest; ForecastKit reads them from there. At low confidence the app says "early outlook, it can change".

### Cadence, fallback, staleness
- GFS cycles 00, 06, 12, 18 UTC. The 0.25 degree files to +120 h are complete on AWS about 3.5 h later. The workflow starts at 03:50, 09:50, 15:50, 21:50 UTC and waits up to 40 min for the expected cycle; if it has not landed it takes the newest complete one. A cycle already published is skipped. A run appears on the site about 4 to 5 hours after its cycle time (`ForecastHorizon.publishDelayHours` = 4.5). The next one is expected 6 h later (`validUntil` = run time + 10.5 h).
- Missing tile in the newest run (404 or damaged): ForecastKit asks the previous run's manifest and reads that tile at the previous run's own timeline; samples taken from it carry `fromPreviousRun`. A point with no tile in either run has no category (`nil`), and the profile says how much of the flight has data (`coverage`).
- Manifest unreachable: the cached manifest and tiles are used (`manifestFromCache`). Nothing cached and no network: the call throws; the app shows "Waiting for a connection".
- Stale: a run older than 12 h at fetch time is stale (`isStale(at:)`): two runs were missed. The app says so.
- If the job fails, nothing is published and the old run stays live. The workflow never deletes data before the new run is complete.
- The forecast **opens** when a run reaches the landing: landing minus 120 h, rounded up to the next cycle, plus 4.5 h (`ForecastHorizon.opensAt`).

### What the model does not know (put these in the Learn and About texts, and do not claim more)
- The direct great-circle line, not the filed route, no plane type, no pilot choices, no ATC changes.
- Flight time ignores wind: cruise ground speed 470 kt. On long routes real block times differ by up to an hour or so (jet stream). v1 shifts nothing for it. (The tiles could carry cruise wind later; the job already reads U and V.)
- Light turbulence below FL236, convective storms and mountain waves near the ground are not forecast. Climb and descent are a coarse stand-in from FL236 to FL266.
- Polar routes above about 80 degrees latitude: the index is computed with a clamped metric and is not validated.
- Calibrated on US pilot reports in daytime at analysis time; oceans, other continents and nights are not validated. Pilot reports are biased towards bumps.

### Attribution text
Manifest `attribution` and the first line of the About list (`Attribution.indexText`): **"Turbulence index computed by Albaro from NOAA GFS model data. Not endorsed by NOAA. Not an official forecast. Not for flight planning or operations."**
ForecastKit `Attribution.items()` lists, in this order: the line above; "Contains NOAA data: Global Forecast System (GFS), published through NOAA Open Data Dissemination on AWS." (https://registry.opendata.aws/noaa-gfs-bdp-pds/); "Airport data from OurAirports (public domain)." (https://ourairports.com/data/); "IANA time zone database (public domain)." (https://www.iana.org/time-zones). The screens show this list; they do not type their own.

## Measured numbers (2026-12-16, run 20261216_00, home connection in Europe)

| What | Value | Limit |
|---|---|---|
| Whole run, local | 62 to 66 s (download 568 MB in 615 requests, 17 s CPU) | under 20 min on a free runner. Not measured on a runner (no Actions run was made); the download dominates, so expect a few minutes |
| Tiles per run | 432 files, 6.6 MB (7.1 MB on disk with both manifests) | under 60 MB. Kept on the site: two runs, about 14 MB |
| Largest tile file | 26 KB (a 24 h block); smallest 1.2 KB (the single-step block at hour 120 over the pole) | |
| Route check, average over departures 0 to 100 h after the run | JFK-LAX 3,974 km: 3 files, **54 KB** (max 75 KB). LHR-JFK 5,541 km: 4 files, **78 KB** (99 KB). SYD-LAX 12,061 km: 8 files, **148 KB** (170 KB). FRA-SIN 10,278 km: 6 files, **115 KB** (128 KB). Plus the 1.3 KB manifest | under 1 MB |
| Worst case: every hour of every tile on the route | JFK-LAX 237 KB, LHR-JFK 365 KB, FRA-SIN 535 KB, SYD-LAX 732 KB | |
| Swift tests | 51, all pass (`swift test` in the package, 1.8 s) | |

Bandwidth: at 150 KB a check, Pages' soft limit of 100 GB a month is about 650,000 checks a month.

## Hosting: what was chosen and how to switch it on

**Chosen:** the workflow and the job code live in the **public** repo `SlohGPT/albaro-data` (main branch). The job force-pushes one fresh orphan commit to its branch `gh-pages`, and GitHub Pages serves that branch. Why: a public repo gets free, unlimited Actions minutes; the built-in `GITHUB_TOKEN` can push to its own repo, so there is **no secret, no personal token and no deploy key**; a private repo would need a token to push to the public one. The job code is public (it is a published formula plus a downloader, nothing secret). The source of truth stays in this repo (`forecast/`); `forecast/sync_to_data_repo.sh` copies it over. The workflow file in this repo is at `forecast/data-repo/.github/workflows/forecast.yml`, **not** in `.github/workflows/`, so it does not run (and burn private minutes) here.

**Steps for the lead (nothing was created):**
1. Create the repo (public, GitHub account SlohGPT, no template):
   `gh repo create SlohGPT/albaro-data --public --description "Forecast tiles for Turbulence Forecast: Albaro" --clone` (anywhere outside this repo).
2. `zsh forecast/sync_to_data_repo.sh /path/to/albaro-data`, then in that clone `git add -A && git commit -m "Forecast job" && git push origin main` (commit as SlohGPT).
3. Check the repo setting Settings, Actions, General, Workflow permissions. The workflow asks for `contents: write` and `actions: write` itself; only if the account forces "read" for everything, switch it to "Read and write".
4. Run it once by hand: `gh workflow run forecast.yml -R SlohGPT/albaro-data` (or Actions tab, forecast, Run workflow). Watch it with `gh run watch -R SlohGPT/albaro-data`. It ends with a new branch `gh-pages` holding `manifest.json` and `runs/`.
5. Turn Pages on (after the branch exists): `gh api -X POST repos/SlohGPT/albaro-data/pages -f "source[branch]=gh-pages" -f "source[path]=/"` (or Settings, Pages, Source "Deploy from a branch", branch `gh-pages`, folder `/`). No custom domain, no HTTPS setting needed.
6. After about a minute `https://slohgpt.github.io/albaro-data/manifest.json` must return the manifest. That base URL goes into the app (`URLSessionForecastFetcher(baseURL:)`), one constant. A custom domain later (for example `data.albaro.app`) only changes that constant.
7. After a day: four green runs in the Actions tab, `run.time` in the manifest within about 5 h of now. If a run is red, the old forecast stays live (nothing breaks), read the log.

**No tokens, secrets, repo variables or new accounts are needed.** Everything is on the existing SlohGPT GitHub account.

Risks to know:
- GitHub Pages' terms say it is not for a business site or "commercial software as a service". We host public weather data files, not a storefront or a service with accounts, which is a gray area. The tile layout does not depend on the host: if GitHub objects, the same files can go to Cloudflare Pages or R2 (free, needs a Cloudflare account) by changing the base URL and the publish step. Not tested.
- GitHub switches scheduled workflows off after 60 days without repository activity in a public repo. The workflow re-enables itself on every run (`gh api -X PUT .../workflows/forecast.yml/enable`); if the forecast ever stops, the manifest's `run.time` goes stale and the app shows it.
- Scheduled runs on GitHub are often delayed 5 to 30 minutes; the wait inside the job covers that.
- Pages builds are soft-limited to 10 an hour; we publish 4 a day. Published site limit 1 GB; ours is about 14 MB.
- The AWS bucket and the PIREP archive are public and unauthenticated, with no stated rate limit for this use. The job makes about 650 requests per run.

## ForecastKit (`app/Packages/ForecastKit`, iOS 17, macOS 14, no dependencies)

Add it as a local package in `app/project.yml` (the lead wires it; the widget does not link it). Everything below is `public`.

**Airports**
```swift
struct Airport: Identifiable, Hashable, Codable, Sendable {
    var iata, icao, name, city, country: String; var coordinate: Coordinate; var timeZoneIdentifier: String
    var id: String; var timeZone: TimeZone?
}
struct AirportDirectory: Sendable {
    let airports: [Airport]
    init(airports: [Airport])
    static func bundled() throws -> AirportDirectory           // 3,244 airports from Resources/airports.tsv (267 KB)
    static func parse(tsv: String) -> AirportDirectory
    func airport(iata: String) -> Airport?
    func search(_ text: String, limit: Int = 20) -> [Airport]   // IATA/ICAO exact, then city, then name words; no accents, no case
}
```
Large and medium airports with scheduled service and an IATA code (OurAirports, public domain); 890 small airports with scheduled service are not in v1. Time zones: OurAirports has none. US, Canada, Brazil, Australia, Mexico and China use hand-written state or province rules; every other country takes the IANA zone (public domain `zone.tab`) whose reference city is nearest, with zones that have the same UTC offsets all through 2026 and 2027 merged. Checked: 73 well-known airports, all with the right offsets in winter and summer. It can be wrong right on a zone border in the other multi-zone countries (Russia, Indonesia, Argentina, Chile). The Add Flight screen should show the zone it assumed ("Departs 14:35 New York time") and let the person correct it. Rebuild: `python3 forecast/airports/build_airports.py --airports airports.csv --out .../airports.tsv`.

**Flight and time**
```swift
struct FlightPlan: Equatable, Codable, Sendable {
    var departure: Airport; var arrival: Airport; var departureTime: Date          // pushback, absolute
    init(departure:arrival:departureTime:)
    init(departure:arrival:localYear:month:day:hour:minute:) throws                // local clock at the departure airport
    var distanceKm: Double
}
struct FlightTimeModel: Equatable, Codable, Sendable {      // .standard: taxi out 15 min, climb 22 min over 160 km, cruise 470 kt, descent 25 min over 190 km, taxi in 7 min
    func timeline(distanceKm: Double) -> FlightTimeline
}
struct FlightTimeline: Equatable, Codable, Sendable {       // blockMinutes, airborneMinutes, minutes(atKm:), phase(atKm:) -> .climb/.cruise/.descent
}
enum GreatCircle { static func distanceKm(from:to:) -> Double; static func point(from:to:fraction:) -> Coordinate; static func samples(from:to:stepKm:) -> [(km: Double, coordinate: Coordinate)] }
```

**Reading the data**
```swift
protocol ForecastFetching: Sendable { func data(at path: String) async throws -> Data }       // path relative to the site root
struct URLSessionForecastFetcher: ForecastFetching { init(baseURL: URL, session: URLSession = .shared) }
final class FakeForecastFetcher: ForecastFetching { init(files: [String: Data]); set(_:_:); setOffline(_:); requests; bytesServed }
protocol ForecastCaching: Sendable { read, write, removeRuns(except:) }
final class DiskForecastCache: ForecastCaching { init(directory: URL) }       // use Caches/ForecastKit; deleted runs older than the previous one
final class InMemoryForecastCache: ForecastCaching
struct ForecastManifest: Codable { static func decode(_ data: Data) throws -> ForecastManifest; category(forByte:), indexValue(forByte:), confidence(leadHours:), ageHours(at:) ... }
struct ForecastTile { static func decode(_ data: Data) throws -> ForecastTile }
struct ForecastField { init(manifest:tiles:); mutating insert(_:for:); func lookup(_ c: Coordinate, at: Date, levelIndex: Int) -> Lookup }
```

**The service the screens call**
```swift
actor ForecastService {
    init(fetcher: ForecastFetching, cache: ForecastCaching, now: @escaping @Sendable () -> Date = { Date() })
    func manifest(forceRefresh: Bool = false) async throws -> (manifest: ForecastManifest, fromCache: Bool)
    func forecast(for plan: FlightPlan, options: ProfileOptions = ProfileOptions()) async throws -> RouteForecast
    func refresh(_ plans: [FlightPlan], budget: TimeInterval = 25, options: ProfileOptions = ProfileOptions()) async -> [(plan: FlightPlan, outcome: RefreshOutcome)]   // .updated / .failed / .skipped; nearest first; skips flights not open yet or landed
}
struct RouteForecast: Codable, Equatable, Sendable {     // keep one per flight (forecasts/<id>.json)
    var profile: RouteProfile
    var issuedAt: Date; var runID: String; var fetchedAt: Date; var validUntil: Date
    var manifestFromCache: Bool; var missingTiles: Int; var usedPreviousRun: Bool; var bytesDownloaded: Int; var attribution: String
    func runAgeHours(at: Date) -> Double; func isStale(at: Date) -> Bool
}
enum ForecastHorizon {
    static func opensAt(_ plan: FlightPlan, model:, horizonHours: Double = 120) -> Date
    static func state(_ plan: FlightPlan, now: Date, ...) -> State          // .opensAt(Date) / .open / .past
}
enum Attribution { static func items(manifest: ForecastManifest? = nil) -> [Item] }       // title, text, url
```

**The profile (what the chart, verdict and widget snapshot are made from)**
```swift
enum TurbulenceCategory: Int, Comparable, Codable { case calm, light, moderate, severe }
enum Confidence: Int, Comparable, Codable { case low, medium, high }
struct RouteProfile: Codable, Equatable {
    var plan: FlightPlan; var distanceKm: Double; var timeline: FlightTimeline
    var samples: [RouteSample]          // every <= 25 km: km, minute (after pushback), coordinate, phase, time, leadHours, category ("expected"), indexValue,
                                        //   couldReach (roughest cruise level), couldReachIndex, levelFL, confidence, fromPreviousRun. nil category = no data
    var segments: [RouteSegment]        // runs of equal category: category?, startKm/endKm, startMinute/endMinute, peakIndex, peakCoordinate, peakMinute
    var bumpiest: BumpiestStretch?      // highest category, then highest index; category, start/end/peak minute, peakCoordinate, peakIndex, phase, levelFL, minutes. nil if all calm
    var overall: TurbulenceCategory?    // the one word: highest category that at least 3 % (severe), 10 % (moderate), 25 % (light) of the airborne time reaches; nil without data
    var peak: TurbulenceCategory?       // worst anywhere
    var coverage: Double; var confidence: Confidence?; var runID: String; var runTime: Date
    func share(atLeast: TurbulenceCategory) -> Double
    var minutesByCategory: CategoryMinutes
    func series(everyMinutes: Double = 10) -> [SeriesPoint]      // minute, coordinate, phase, expected, couldReach: the chart
    func bins(minutes: Double = 10) -> [(startMinute: Double, category: TurbulenceCategory?)]
}
struct ProfileOptions { stepKm = 25; levelPolicy: LevelPolicy = .typical; summary: SummaryRule = .standard; model: FlightTimeModel = .standard }
enum LevelPolicy { case typical /* median of FL300/340/386 */, worstLevel, level(hPa: Int) }
```
"Expected" = the middle value of the three cruise levels; "could reach" = the roughest of them. Climb and descent use the mean of the two lower levels (FL236 and FL266) for both. Minutes count from pushback, so a minute offset in the UI ("2 h 10 min in") is `minute - timeline.taxiOutMinutes` if the screen counts from take-off, or `minute` if it counts from the departure time the person typed.

**Previews and tests**: `FixtureForecast.forecast(for:scenario:)` with `.calm`, `.light`, `.bumpy`, `.rough` returns a full `RouteForecast` with `runID == "fixture"`, no network. Test fixture for ForecastKit's own tests: `Tests/ForecastKitTests/Fixtures/site` (two real runs, 18 tiles, 0.87 MB) and `golden.json` (180 cell values read by the Python reference decoder; the Swift decoder must match them).

## Files
`forecast/albaro_forecast/` job · `forecast/calibration/` calibration script, `cutpoints.json`, `report.txt` · `forecast/airports/` airports build and `zone.tab` · `forecast/data-repo/` workflow and README for the public repo · `forecast/sync_to_data_repo.sh` · `forecast/make_golden.py` · `app/Packages/ForecastKit/`.
