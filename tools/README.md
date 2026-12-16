# Refresh the NYC Traffic Count Explorer

The source is NYC DOT's [Automated Traffic Volume Counts](https://data.cityofnewyork.us/Transportation/Automated-Traffic-Volume-Counts/7ym2-wayt/about_data). The importer reads the [full CSV](https://data.cityofnewyork.us/api/v3/views/7ym2-wayt/export.csv?accessType=DOWNLOAD) and checks its row count against the [dataset metadata](https://data.cityofnewyork.us/api/views/7ym2-wayt.json). A release date and the last observation date describe different events. Both are recorded in the JSON metadata.

## Build

Run from the repository root with Python 3.11 or newer. Choose a fresh staging directory. The script leaves the running site alone.

```sh
python3 -m pip install "pandas>=2.2,<3" "pyproj>=3.6,<4"
python3 tools/refresh_atr.py --out ../atr-next
```

For a downloaded snapshot, add `--csv counts.csv --metadata 7ym2-wayt.json`. By default conflicts are checked against the current checkout. To use another prior release, pass `--baseline path/to/atr_series.json` and keep its series directory alongside it.

## How a reading reaches the map

- The survey request ID identifies a collection request, which can include multiple roads. Each series groups observations by LION SegmentID and DOT direction across requests. A single-direction segment keeps its numeric string key. On segments with multiple directions each key has a suffix such as `87808_NB`. The exported CSV keeps the numeric segment ID and direction in their own columns.
- Assemble `Yr, M, D, HH, MM` into local ISO minute timestamps. Use DOT's documented 15-minute volume convention and multiply Vol by four for hourly-equivalent flow. For example, 25 vehicles in a quarter hour represents 100 veh/h. Keep measured zeros and time gaps. Some historical samples occur off quarter hours. The source has no separate interval-duration field, so this conversion does not infer a new duration from gaps.
- The latest survey per segment and direction supplies its street label and point. Convert WktGeom from New York Long Island State Plane feet (EPSG:2263) to WGS84 (EPSG:4326), then store Leaflet latitude before longitude. Pins at identical coordinates separate when the cluster expands. The Google Maps link keeps the original coordinates.
- `marker_ids.json` maps marker names to series keys and holds coordinates. `atr_series.json` holds labels, sorted years, directions and a part number. `series/0.json` through `series/f.json` contain paired x and y arrays in chronological order. The part is the last hexadecimal digit of SegmentID, so different directions on the same street load together. The page loads the two indexes once, then retrieves counts when a marker is selected.
- The year filter determines which markers appear. Opening a marker or downloading a CSV gives its full history in the selected direction.

## Review before publishing

Review the printed counts and the latest DOT attachments. Compare the year range, segment coverage, source revision and any conflicts with the last build. The map reads the source date and year range automatically. For a local preview, copy the current index.html and taxi icons to the staging directory and serve that directory with `python3 -m http.server --directory ../atr-next`. After validation, update both JSON indexes, the series directory and tools/atr_conflicts.csv together in one commit.

- The [DOT errata workbook](https://data.cityofnewyork.us/api/views/7ym2-wayt/files/5d84797d-5e2e-45a7-8ad7-8d055d37c82a?download=true&filename=ATR%20Location_Errors2025.xlsx) identifies request 38291 on DeKalb Avenue, segment 30283. The importer applies its December 3–11, 2024 dates to the affected December 2025 rows only. It stops if the correction would be ambiguous.
- For two different counts at the same time, segment and direction, keep the prior displayed count only if it is one of the current DOT candidates for that direction. The [conflict log](atr_conflicts.csv) preserves the source candidates in vehicles per 15 minutes and the selection. These choices preserve continuity and do not establish which count is correct. New unresolved conflicts stop the import. The March 2026 release has 5,146 such time slots on six segments.
- The March 20, 2026 release contains 1,875,154 source rows. After resolving collisions there are 1,870,008 readings in 3,937 series on 3,391 segments. The last observation is February 3, 2026 at 23:45. The source also has one negative Vol on segment 145593 at 2010-09-21 00:00. For compatibility it remains −4 veh/h in the CSV, outside the zero-based chart. Treat it as invalid for analysis.
- For a spot check, Bronxwood Avenue segment 87808 on April 10, 2018 at 03:00 has 12 veh/h northbound and 8 veh/h southbound. Filtering to 2026 should show 13 directional markers with 9,120 readings from 2026.
