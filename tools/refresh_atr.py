#!/usr/bin/env python3
"""Prepare a reviewed, reproducible export for the NYC Traffic Count Explorer."""
import argparse
import csv
from datetime import date, datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

import pandas as pd
from pyproj import Transformer

PORTAL = 'https://data.cityofnewyork.us'
METADATA = PORTAL + '/api/views/7ym2-wayt.json'
EXPORT = PORTAL + '/api/v3/views/7ym2-wayt/export.csv?accessType=DOWNLOAD'
FIELDS = 'requestid boro yr m d hh mm vol segmentid wktgeom street fromst tost direction'.split()
DIRECTIONS = {'NB', 'SB', 'EB', 'WB', 'NS', 'EW'}
CRS = Transformer.from_crs(2263, 4326, always_xy=True)
PAIR = ['segmentid', 'direction']
SLOT = PAIR + ['time']


def fetch(url, path):
    request = Request(url, headers={'Accept-Encoding': 'gzip', 'User-Agent': 'NYC-Traffic-Count-Explorer/1.0'})
    with urlopen(request, timeout=300) as response, path.open('wb') as dest:
        body = gzip.GzipFile(fileobj=response) if response.headers.get('Content-Encoding') == 'gzip' else response
        shutil.copyfileobj(body, dest)


def load_source(path, meta):
    if meta['id'] != '7ym2-wayt':
        raise ValueError('Wrong NYC dataset')
    frame = pd.read_csv(path, keep_default_na=False, thousands=',', encoding='utf-8-sig')
    frame.columns = frame.columns.str.strip().str.lower()
    expected = int(next(c for c in meta['columns'] if c['fieldName']=='requestid')['cachedContents']['count'])
    if set(frame.columns) != set(FIELDS) or len(frame) != expected:
        raise ValueError(f'Check schema and file completeness. Expected {expected:,} rows, read {len(frame):,}.')
    for field in 'requestid yr m d hh mm vol segmentid'.split():
        if not pd.api.types.is_integer_dtype(frame[field]):
            raise ValueError(f'Noninteger field: {field}')
    if not set(frame.direction) <= DIRECTIONS or not frame.hh.between(0,23).all() or not frame.mm.between(0,59).all():
        raise ValueError('Unrecognized direction or invalid time')
    # NYC wall times. Avoid converting through a browser or UTC time zone.
    frame['time'] = pd.to_datetime(dict(year=frame.yr, month=frame.m, day=frame.d,
                                        hour=frame.hh, minute=frame.mm), errors='raise')
    return frame


def as_point(wkt):
    match = re.fullmatch(r'POINT\s*\(\s*([\d.]+)\s+([\d.]+)\s*\)', wkt.strip())
    if not match:
        raise ValueError(f'Unexpected point {wkt!r}')
    lon, lat = CRS.transform(*map(float, match.groups()), errcheck=True)
    if not (40.45 < lat < 40.96 and -74.3 < lon < -73.65):
        raise ValueError(f'Check point outside NYC: {wkt}')
    return [lat, lon]


def apply_errata(frame):
    # NYC DOT, ATR Location_Errors2025.xlsx, row 3, "Direction Errors".
    # Only shift the specific misdated range, never data already corrected by DOT.
    affected = ((frame.requestid == 38291) & (frame.segmentid == 30283) &
                (frame.direction == 'WB') & (frame.yr == 2025) &
                (frame.m == 12) & frame.d.between(3,11))
    if affected.any():
        if affected.sum() != 864 or (frame.segmentid.eq(30283) & frame.requestid.eq(38291) & frame.yr.eq(2024)).any():
            raise ValueError('Review latest DeKalb Avenue errata before shifting dates')
        frame.loc[affected, 'time'] -= pd.DateOffset(years=1)
    return int(affected.sum())


def previous_series(baseline, pairs):
    """Accept the original full database or the current partitioned format."""
    summary = json.loads(baseline.read_text(encoding='utf-8'))['atr_series']
    selected = {}
    parts = {}
    for key, row in summary.items():
        pair = (int(key.split('_')[0]), row['direction'])
        if pair not in pairs:
            continue
        if 'part' in row:
            part = row['part']
            if not re.fullmatch(r'[0-9a-f]', part):
                raise ValueError('Invalid partition')
            if part not in parts:
                path = baseline.parent / 'series' / (part+'.json')
                parts[part] = json.loads(path.read_bytes())['atr_series']
            row = parts[part][key]
        selected[pair] = dict(zip(row['x'], row['y'], strict=True))
    return selected


def resolve_conflicts(frame, baseline, dest):
    # Retain the prior value only if the source still supports it for this direction.
    # Never let row order decide. Stop for manual review on unknown conflicts.
    candidates = frame[frame.duplicated(SLOT, keep=False)]
    fallback = previous_series(baseline, candidates.groupby(PAIR).groups) if len(candidates) else {}
    drop = []
    missing = 0
    with dest.open('w', encoding='utf-8', newline='') as f:
        out = csv.writer(f, lineterminator='\n')
        out.writerow(['segment_id','direction','timestamp','request_ids','candidate_volumes_15min','retained_volume_15min','reason'])
        for (seg, direction, stamp), rows in candidates.groupby(SLOT):
            ts = stamp.isoformat(timespec='minutes')
            values = sorted(set(rows.vol))
            prev = fallback.get((seg,direction), {}).get(ts)
            keep = values[0] if len(values)==1 else next((v for v in values if v*4 == prev), None)
            reason = 'identical' if len(values)==1 else 'unresolved' if keep is None else 'matches prior same-direction series'
            out.writerow([seg, direction, ts, '|'.join(map(str,sorted(set(rows.requestid)))),
                          '|'.join(map(str,values)),keep,reason])
            if keep is None:
                missing += 1
                continue
            chosen = rows[rows.vol == keep].index[0]
            drop.extend(i for i in rows.index if i != chosen)
    if missing:
        raise ValueError(f'{missing} unresolved conflicts. Review {dest} before publishing.')
    return frame.drop(index=drop), len(drop)


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',',':'))+'\n', encoding='utf-8')


def write_site(dest, info, data, markers, positions):
    # Keep both directions in the same file. Only the small index is needed at map startup.
    (dest/'series').mkdir(exist_ok=True)
    parts = {f'{i:x}': {} for i in range(16)}
    summary = {}
    for key, rec in data.items():
        part = f"{int(rec['segment_id']) % 16:x}"
        parts[part][key] = {'x': rec['x'], 'y': rec['y']}
        summary[key] = {k: v for k,v in rec.items() if k not in ('x','y')}
        summary[key]['part'] = part
    versions = {}
    for part, values in parts.items():
        path = dest/'series'/f'{part}.json'
        write_json(path, {'atr_series': values})
        versions[part] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    info['parts'] = versions
    write_json(dest/'atr_series.json', dict(meta=info, atr_series=summary))
    write_json(dest/'marker_ids.json', dict(meta=info, marker_ids=markers, locations=positions))


def prepare(path, meta, baseline, dest):
    frame = load_source(path, meta)
    initial = len(frame)
    fixed = apply_errata(frame)
    frame, duplicates = resolve_conflicts(frame, baseline, dest/'tools'/'atr_conflicts.csv')
    frame = frame.sort_values(SLOT, ignore_index=True)
    if frame.duplicated(SLOT).any():
        raise ValueError('Duplicate directional timestamps remain')
    multi = frame.groupby('segmentid').direction.nunique().gt(1)
    source_date = datetime.fromtimestamp(meta['rowsUpdatedAt'], timezone.utc).date().isoformat()
    with path.open('rb') as f:
        source_hash = hashlib.file_digest(f, 'sha256').hexdigest()
    info = dict(source='NYCDOT', dataset='7ym2-wayt', build_date=date.today().isoformat(),
                source_date=source_date, source_sha256=source_hash, source_rows=initial,
                description='Hourly-equivalent flow (veh/h) from 15-minute counts, by street segment and direction',
                min_year=int(frame.time.dt.year.min()), max_year=int(frame.time.dt.year.max()),
                latest=frame.time.max().isoformat(timespec='minutes'), date_corrections=fixed,
                duplicate_rows_resolved=duplicates, negative_counts=int((frame.vol<0).sum()))
    data, markers, positions = {}, {}, {}
    # Format each timestamp once, then group the sorted local readings.
    frame['stamp'] = frame.time.dt.strftime('%Y-%m-%dT%H:%M')
    frame['year'] = frame.time.dt.year
    for (segment, direction), group in frame.groupby(PAIR, sort=False):
        segment_id = str(segment)
        key = f'{segment}_{direction}' if multi[segment] else segment_id
        name = f'marker_{segment}_{direction}'
        # Use the latest survey location on this segment in this direction.
        last = group.iloc[-1]
        title = str(last.street).strip()
        if last.fromst: title += ' from ' + str(last.fromst).strip()
        if last.tost: title += ' to ' + str(last.tost).strip()
        years = sorted(map(int, group.year.unique()))
        data[key] = dict(title=f'{title} [{direction}]', segment_id=segment_id, direction=direction,
                         x=group.stamp.tolist(), y=(4 * group.vol).tolist(),
                         min_year=years[0], max_year=years[-1], years=years)
        markers[name] = key
        positions[name] = as_point(last.wktgeom)
    if len(markers)!=len(data) or sum(len(r['x']) for r in data.values())+duplicates!=initial:
        raise ValueError('Marker or observation accounting failed')
    write_site(dest, info, data, markers, positions)
    print(json.dumps(dict(**info, segments=len(multi), multiple_directions=int(multi.sum()),
                          markers=len(data), observations=len(frame)), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv', type=Path, help='Downloaded NYC Open Data CSV')
    parser.add_argument('--metadata', type=Path, help='Matching 7ym2-wayt.json metadata')
    parser.add_argument('--baseline', type=Path, default=Path(__file__).resolve().parents[1]/'atr_series.json')
    parser.add_argument('--out', type=Path, required=True, help='Separate, empty staging directory')
    args = parser.parse_args()
    if bool(args.csv) != bool(args.metadata):
        parser.error('Specify --csv and --metadata together, or omit both for a live download')
    if args.out.exists() and any(args.out.iterdir()):
        parser.error('Use an empty staging directory')
    (args.out/'tools').mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        path = args.csv or Path(tmp)/'counts.csv'
        info = args.metadata or Path(tmp)/'7ym2-wayt.json'
        if not args.csv:
            fetch(METADATA, info)
            fetch(EXPORT, path)
        prepare(path, json.loads(info.read_bytes()), args.baseline, args.out)


if __name__ == '__main__':
    main()
