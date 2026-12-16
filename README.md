# albaro-data

Turbulence forecast tiles for the iPhone app **Turbulence Forecast: Albaro**. Public data, rebuilt four times a day.

- Source: NOAA GFS 0.25 degree model output (NOAA Open Data Dissemination, AWS bucket `noaa-gfs-bdp-pds`).
- The turbulence index (an Ellrod-type index: vertical wind shear times deformation) is computed by Albaro. It is not a NOAA product.
  **Not endorsed by NOAA. Not an official forecast. Not for flight planning or operations.**
- Output: the `gh-pages` branch (one commit, replaced on every run). It holds the newest run and the one before it.
  Layout and binary format: `docs/spec/03-forecast-data.md` in the albaro repository (copied below as FORMAT.md when published).
- Code: `albaro_forecast/` (Python, numpy and pygrib). Calibration of the four categories against pilot reports: `calibration/`.
- Licence of the code: MIT. The data files are derived from public-domain NOAA data.
