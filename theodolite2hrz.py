#!/usr/bin/env python3
"""
Convert Theodolite app CSV exports into a horizon file (.hrz / .ghrz).

The output is plain "azimuth altitude" pairs, one per line, in degrees,
which is understood by N.I.N.A. (custom horizon), Stellarium (polygonal
landscape `polygonal_horizon_list`) and other tools using the same format.

Examples
--------
    # One file, default 1-degree bins, keep the highest altitude per bin
    python3 theodolite2hrz.py "SV130 Interior.csv" -o sv130.ghrz

    # Merge several sweeps, keep the lowest altitude, smooth over 5 degrees
    python3 theodolite2hrz.py *.csv --merge min --smooth 5 -o horizon.ghrz
"""

from __future__ import annotations

import argparse
import csv
import math
import statistics
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class Sample:
    time: datetime | None
    azimuth: float   # degrees, 0 <= az < 360, true north
    altitude: float  # degrees above (+) / below (-) level
    lat: float | None
    lon: float | None
    source: str


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------

def _float(value: str | None) -> float | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y.%m.%d_%H.%M.%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            pass
    return None


def read_theodolite_csv(path: Path, warn) -> list[Sample]:
    """Read one Theodolite CSV export into a list of samples."""
    samples: list[Sample] = []
    magnetic_warned = False
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            return samples
        fields = {f.strip().upper(): f for f in reader.fieldnames}
        missing = [c for c in ("VERT",) if c not in fields]
        if missing or ("HDG_MILS" not in fields and "HDG_DEG" not in fields):
            raise ValueError(
                f"{path}: does not look like a Theodolite CSV "
                f"(need HDG_DEG or HDG_MILS, and VERT columns)"
            )

        def get(row, name):
            key = fields.get(name)
            return row.get(key) if key else None

        for lineno, row in enumerate(reader, start=2):
            # Prefer HDG_MILS (6400 per circle). Current Theodolite exports
            # derive it from whole degrees, but it is no worse than HDG_DEG.
            mils = _float(get(row, "HDG_MILS"))
            deg = _float(get(row, "HDG_DEG"))
            if mils is not None:
                az = mils * 360.0 / 6400.0
            elif deg is not None:
                az = deg
            else:
                warn(f"{path.name}:{lineno}: no heading, skipped")
                continue

            alt = _float(get(row, "VERT"))
            if alt is None:
                warn(f"{path.name}:{lineno}: no vertical angle, skipped")
                continue

            units = (get(row, "VH_UNITS") or "DEG").strip().upper()
            if units.startswith("MIL"):
                alt = alt * 360.0 / 6400.0
            elif units.startswith("RAD"):
                alt = math.degrees(alt)

            hdg_type = (get(row, "HDG_TYPE") or "TRUE").strip().upper()
            if hdg_type != "TRUE" and not magnetic_warned:
                warn(f"{path.name}: heading type is {hdg_type!r}, not TRUE; "
                     f"azimuths will not be referenced to true north")
                magnetic_warned = True

            samples.append(Sample(
                time=_parse_time(get(row, "DATE_TIME")),
                azimuth=az % 360.0,
                altitude=alt,
                lat=_float(get(row, "LAT_DEG")),
                lon=_float(get(row, "LON_DEG")),
                source=path.name,
            ))
    return samples


# --------------------------------------------------------------------------
# Processing
# --------------------------------------------------------------------------

def ang_diff(a: float, b: float) -> float:
    """Smallest signed difference a - b on a circle, in (-180, 180]."""
    d = (a - b) % 360.0
    return d - 360.0 if d > 180.0 else d


def same_run(prev: Sample | None, s: Sample, max_gap_s: float = 2.0) -> bool:
    """True if `s` continues the same uninterrupted recording as `prev`."""
    if prev is None or prev.source != s.source:
        return False
    if s.time and prev.time:
        return abs((s.time - prev.time).total_seconds()) <= max_gap_s
    return True


def parse_time_window(spec: str):
    """Parse 'HH:MM:SS-HH:MM:SS' (optionally 'FILE@HH:MM:SS-HH:MM:SS')."""
    from datetime import time as dtime
    source, _, rng = spec.rpartition("@")
    try:
        start, end = (dtime.fromisoformat(x.strip().replace(".", ":"))
                      for x in rng.split("-"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"bad time window {spec!r}; expected HH:MM:SS-HH:MM:SS")
    return (source or None, start, end)


def exclude_time_windows(samples: list[Sample], windows
                         ) -> tuple[list[Sample], list[Sample]]:
    """Drop samples recorded inside any (source, start, end) window."""
    kept, dropped = [], []
    for s in samples:
        t = s.time.time() if s.time else None
        hit = t is not None and any(
            (src is None or src in (s.source, Path(s.source).stem))
            and start <= t <= end
            for src, start, end in windows)
        (dropped if hit else kept).append(s)
    return kept, dropped


def reject_heading_spikes(samples: list[Sample], max_step: float,
                          max_gap_s: float = 2.0
                          ) -> tuple[list[Sample], list[Sample]]:
    """
    Drop samples whose heading jumps more than `max_step` degrees from the
    immediately preceding sample of the same recording. Phone compasses
    tend to swing wildly when pointed steeply up; those swings otherwise
    create false peaks. A time gap larger than `max_gap_s` (the user paused
    the recording) starts a new run, so jumps between runs survive.
    Comparing against the previous raw sample (not the last kept one) means
    the filter recovers as soon as the compass settles at its new heading.
    """
    kept: list[Sample] = []
    dropped: list[Sample] = []
    prev: Sample | None = None
    for s in samples:
        new_run = not same_run(prev, s, max_gap_s)
        if new_run or abs(ang_diff(s.azimuth, prev.azimuth)) <= max_step:
            kept.append(s)
        else:
            dropped.append(s)
        prev = s
    return kept, dropped


def merge_into_bins(samples: list[Sample], resolution: float, mode: str,
                    bridge: float = 15.0) -> dict[int, float]:
    """
    Group samples into azimuth bins of `resolution` degrees and merge each
    bin's altitudes into one value (max or min). This also collapses the
    exact duplicate rows Theodolite writes when the device is held still.

    Each recording is treated as a continuous path: when two consecutive
    samples of the same run are up to `bridge` degrees apart, the bins the
    path passes over get linearly interpolated altitudes. Without this, a
    fast pan that skips a bin leaves it to be filled by some other sweep
    only, which punches false notches (or spikes) into the horizon.
    """
    nbins = round(360.0 / resolution)
    pick = max if mode == "max" else min
    bins: dict[int, float] = {}

    def put(b: int, alt: float) -> None:
        bins[b] = alt if b not in bins else pick(bins[b], alt)

    prev: Sample | None = None
    for s in samples:
        put(round(s.azimuth / resolution) % nbins, s.altitude)
        if bridge > 0 and same_run(prev, s):
            d = ang_diff(s.azimuth, prev.azimuth)
            if 0 < abs(d) <= bridge:
                a0, a1 = prev.azimuth, prev.azimuth + d
                lo, hi = min(a0, a1), max(a0, a1)
                for k in range(math.ceil(lo / resolution),
                               math.floor(hi / resolution) + 1):
                    az = k * resolution
                    if lo < az < hi:
                        t = (az - a0) / d
                        put(k % nbins,
                            prev.altitude + t * (s.altitude - prev.altitude))
        prev = s
    return bins


def fill_short_gaps(bins: dict[int, float], resolution: float,
                    max_gap: float) -> dict[int, float]:
    """
    Linearly interpolate across gaps of at most `max_gap` degrees (e.g. where
    a recording was paused mid-obstruction). Wider gaps are left empty so
    that, when several files are merged, another file can supply them.
    """
    if max_gap <= 0 or len(bins) < 2:
        return dict(bins)
    nbins = round(360.0 / resolution)
    keys = sorted(bins)
    out = dict(bins)
    for a, b in zip(keys, keys[1:] + [keys[0] + nbins]):
        span = b - a
        if 1 < span and span * resolution <= max_gap:
            ha, hb = bins[a], bins[b % nbins]
            for k in range(1, span):
                out[(a + k) % nbins] = ha + (hb - ha) * k / span
    return out


def combine_bins(per_file: list[dict[int, float]],
                 mode: str) -> dict[int, float]:
    """Merge several files' bins, keeping the max (or min) per bin."""
    pick = max if mode == "max" else min
    out: dict[int, float] = {}
    for bins in per_file:
        for b, h in bins.items():
            out[b] = h if b not in out else pick(out[b], h)
    return out


def smooth_bins(bins: dict[int, float], resolution: float, window: float,
                method: str) -> dict[int, float]:
    """
    Circular moving-window smoothing over measured bins only (gaps are not
    invented). `window` is the full width in degrees.
    """
    if window <= 0 or len(bins) < 2:
        return dict(bins)
    nbins = round(360.0 / resolution)
    half = max(1, round(window / 2.0 / resolution))
    out: dict[int, float] = {}
    for b in bins:
        vals = [bins[(b + k) % nbins] for k in range(-half, half + 1)
                if (b + k) % nbins in bins]
        out[b] = statistics.median(vals) if method == "median" \
            else statistics.fmean(vals)
    return out


def to_points(bins: dict[int, float], resolution: float,
              close: bool) -> list[tuple[float, float]]:
    """Sorted (azimuth, altitude) list; optionally pinned at 0 and 360."""
    pts = sorted((b * resolution, alt) for b, alt in bins.items())
    if not close or not pts:
        return pts
    if pts[0][0] == 0.0:
        start = pts[0][1]
    else:
        # Linear interpolation across the gap that spans north.
        (az_last, alt_last), (az_first, alt_first) = pts[-1], pts[0]
        span = (360.0 - az_last) + az_first
        t = (360.0 - az_last) / span if span else 0.0
        start = alt_last + t * (alt_first - alt_last)
        pts.insert(0, (0.0, start))
    pts.append((360.0, start))
    return pts


def find_gaps(bins: dict[int, float], resolution: float,
              min_gap: float) -> list[tuple[float, float]]:
    """Azimuth ranges wider than `min_gap` degrees with no measurements."""
    if not bins:
        return [(0.0, 360.0)]
    azs = sorted(b * resolution for b in bins)
    gaps = []
    for a, b in zip(azs, azs[1:] + [azs[0] + 360.0]):
        if b - a > min_gap:
            gaps.append((a, b % 360.0))
    return gaps


def location_spread_m(samples: list[Sample]) -> float:
    """Maximum distance (metres) of any GPS fix from the mean position."""
    fixes = [(s.lat, s.lon) for s in samples
             if s.lat is not None and s.lon is not None]
    if not fixes:
        return 0.0
    lat0 = statistics.fmean(f[0] for f in fixes)
    lon0 = statistics.fmean(f[1] for f in fixes)
    k = 111_320.0
    return max(math.hypot((la - lat0) * k,
                          (lo - lon0) * k * math.cos(math.radians(lat0)))
               for la, lo in fixes)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def format_horizon(points: list[tuple[float, float]], header: list[str],
                   decimals: int) -> str:
    lines = [f"# {h}" if h else "#" for h in header]
    lines.append("# azimuth altitude")
    lines += [f"{az:.{decimals}f} {alt:.{decimals}f}" for az, alt in points]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Visualization (self-contained HTML + inline SVG, no dependencies)
# --------------------------------------------------------------------------

_COMPASS = {0: "N", 45: "NE", 90: "E", 135: "SE", 180: "S",
            225: "SW", 270: "W", 315: "NW", 360: "N"}

_PLOT_CSS = """
.viz-root{color-scheme:light;--surface-1:#ffffff;--surface-2:#f5f5f4;
 --text-primary:#191919;--text-secondary:#666666;--grid:#e6e6e6;--axis:#bdbdbd;
 --series-1:#257de0;--series-2:#f47230;--sample:#8a8a8a;--gap:#ececec}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{
 color-scheme:dark;--surface-1:#191919;--surface-2:#222222;--text-primary:#efefef;
 --text-secondary:#9c9c9c;--grid:#2e2e2e;--axis:#4a4a4a;--series-1:#338ced;
 --series-2:#e76624;--sample:#8c8c8c;--gap:#262626}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#191919;
 --surface-2:#222222;--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#2e2e2e;
 --axis:#4a4a4a;--series-1:#338ced;--series-2:#e76624;--sample:#8c8c8c;--gap:#262626}
html,body{margin:0}
.viz-root{background:var(--surface-1);color:var(--text-primary);min-height:100vh;
 font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;padding:24px 28px;
 box-sizing:border-box}
h1{font-size:20px;margin:0 0 2px;font-weight:600}
.sub{color:var(--text-secondary);margin:0 0 16px}
.stats{display:flex;gap:28px;flex-wrap:wrap;margin:0 0 18px}
.stat b{display:block;font-size:20px;font-weight:600;font-variant-numeric:tabular-nums}
.stat span{color:var(--text-secondary);font-size:12px}
.tog{cursor:pointer;user-select:none}
.tog input{margin:0 6px 0 0;vertical-align:middle;accent-color:var(--series-1)}
.hide-samples .pts-samples,.hide-rejected .pts-rejected{display:none}
.legend{display:flex;gap:18px;flex-wrap:wrap;color:var(--text-secondary);
 font-size:12px;margin:0 0 6px}
.legend i{display:inline-block;vertical-align:middle;margin-right:6px}
.row{display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start}
.panel{position:relative}
.panel h2{font-size:13px;font-weight:600;margin:0 0 6px;color:var(--text-secondary)}
svg text{fill:var(--text-secondary);font-size:11px;font-variant-numeric:tabular-nums}
.tip{position:absolute;pointer-events:none;background:var(--surface-2);
 color:var(--text-primary);border:1px solid var(--axis);border-radius:6px;
 padding:6px 9px;font-size:12px;white-space:nowrap;display:none;
 font-variant-numeric:tabular-nums;box-shadow:0 2px 8px rgba(0,0,0,.12)}
.cap{color:var(--text-secondary);font-size:12px;margin:4px 0 0}
.warn{color:var(--text-secondary);font-size:12px;margin:12px 0 0;max-width:960px}
details{margin-top:18px;color:var(--text-secondary)}
table{border-collapse:collapse;font-size:12px;font-variant-numeric:tabular-nums;
 margin-top:8px}
td,th{padding:2px 14px 2px 0;text-align:right;color:var(--text-primary)}
th{color:var(--text-secondary);font-weight:500}
"""


def _interp_circular(points: list[tuple[float, float]], az: float) -> float:
    """Altitude at `az` by linear interpolation on a closed horizon."""
    if len(points) == 1:
        return points[0][1]
    ext = [(a - 360.0, h) for a, h in points] + points + \
          [(a + 360.0, h) for a, h in points]
    ext.sort()
    for (a0, h0), (a1, h1) in zip(ext, ext[1:]):
        if a0 <= az <= a1:
            return h0 if a1 == a0 else h0 + (az - a0) / (a1 - a0) * (h1 - h0)
    return points[-1][1]


def render_plot_html(points: list[tuple[float, float]],
                     samples: list[Sample], rejected: list[Sample],
                     gaps: list[tuple[float, float]], title: str,
                     subtitle: str, warnings: list[str],
                     hide_samples: bool = False) -> str:
    import html
    import json

    esc = html.escape
    # Keep the plotted line closed even if --no-close was used.
    line_pts = list(points)
    if line_pts and line_pts[0][0] > 0:
        line_pts = [(0.0, _interp_circular(points, 0.0))] + line_pts
    if line_pts and line_pts[-1][0] < 360:
        line_pts.append((360.0, _interp_circular(points, 360.0)))

    all_alts = [s.altitude for s in samples + rejected] + \
               [h for _, h in line_pts]
    y_lo = math.floor(min(min(all_alts), 0.0) / 10.0) * 10.0
    y_hi = 90.0  # always show up to the zenith

    # ---- Cartesian azimuth/altitude chart --------------------------------
    W, H = 960, 440
    ml, mr, mt, mb = 44, 28, 12, 34
    pw, ph = W - ml - mr, H - mt - mb

    def X(az):
        return ml + az / 360.0 * pw

    def Y(alt):
        return mt + (y_hi - alt) / (y_hi - y_lo) * ph

    c = [f'<svg id="cart" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         f'role="img" aria-label="Horizon altitude by azimuth">']
    for a, b in gaps:
        spans = [(a, b)] if b > a else [(a, 360.0), (0.0, b)]
        for s0, s1 in spans:
            c.append(f'<rect x="{X(s0):.1f}" y="{mt}" width="{X(s1)-X(s0):.1f}"'
                     f' height="{ph}" fill="var(--gap)"/>')
    for v in range(int(y_lo), int(y_hi) + 1, 10):
        stroke = "var(--axis)" if v == 0 else "var(--grid)"
        c.append(f'<line x1="{ml}" x2="{ml+pw}" y1="{Y(v):.1f}" '
                 f'y2="{Y(v):.1f}" stroke="{stroke}" stroke-width="1"/>')
        c.append(f'<text x="{ml-8}" y="{Y(v)+4:.1f}" text-anchor="end">'
                 f'{v}°</text>')
    for az, lab in _COMPASS.items():
        c.append(f'<line x1="{X(az):.1f}" x2="{X(az):.1f}" y1="{mt}" '
                 f'y2="{mt+ph}" stroke="var(--grid)" stroke-width="1"/>')
        c.append(f'<text x="{X(az):.1f}" y="{H-14}" text-anchor="middle">'
                 f'{lab} {az}°</text>')
    # obstructed region below the horizon line
    area = " ".join(f"{X(a):.1f},{Y(h):.1f}" for a, h in line_pts)
    c.append(f'<polygon points="{X(0):.1f},{Y(y_lo):.1f} {area} '
             f'{X(360):.1f},{Y(y_lo):.1f}" fill="var(--series-1)" '
             f'fill-opacity="0.10"/>')
    c.append('<g class="pts-samples">')
    for s in samples:
        c.append(f'<circle cx="{X(s.azimuth):.1f}" cy="{Y(s.altitude):.1f}" '
                 f'r="2.5" fill="var(--sample)" fill-opacity="0.45"/>')
    c.append('</g><g class="pts-rejected">')
    for s in rejected:
        c.append(f'<circle cx="{X(s.azimuth):.1f}" cy="{Y(s.altitude):.1f}" '
                 f'r="4" fill="var(--series-2)" stroke="var(--surface-1)" '
                 f'stroke-width="2"/>')
    c.append('</g>')
    c.append(f'<polyline points="{area}" fill="none" stroke="var(--series-1)" '
             f'stroke-width="2" stroke-linejoin="round"/>')
    c.append(f'<line id="xh" y1="{mt}" y2="{mt+ph}" stroke="var(--text-secondary)"'
             f' stroke-width="1" stroke-dasharray="3 3" visibility="hidden"/>')
    c.append(f'<circle id="xd" r="5" fill="var(--series-1)" '
             f'stroke="var(--surface-1)" stroke-width="2" visibility="hidden"/>')
    c.append(f'<circle id="csel" r="5" fill="none" stroke="var(--text-primary)" '
             f'stroke-width="1.5" visibility="hidden"/>')
    c.append(f'<rect id="hit" x="{ml}" y="{mt}" width="{pw}" height="{ph}" '
             f'fill="transparent"/>')
    c.append("</svg>")
    cart_svg = "\n".join(c)

    # ---- Polar sky view (zenith centre, compass orientation) -------------
    # Outer ring is altitude 0; anything below the horizon is pinned to it.
    P = 380
    cx = cy = P / 2
    R = P / 2 - 26

    def polar(az, alt):
        r = R * (90.0 - max(min(alt, 90.0), 0.0)) / 90.0
        t = math.radians(az)
        return cx + r * math.sin(t), cy - r * math.cos(t)

    p = [f'<svg id="sky" viewBox="0 0 {P} {P}" width="{P}" height="{P}" '
         f'role="img" aria-label="Polar view of the horizon, zenith at centre">']
    # Obstruction: everything between the horizon polygon and outer ring.
    hpoly = " ".join("{:.1f},{:.1f}".format(*polar(a, h)) for a, h in line_pts)
    p.append(f'<path fill-rule="evenodd" fill="var(--series-1)" '
             f'fill-opacity="0.18" d="M{cx-R:.1f},{cy} a{R:.1f},{R:.1f} 0 1,0 '
             f'{2*R:.1f},0 a{R:.1f},{R:.1f} 0 1,0 {-2*R:.1f},0 Z '
             f'M{hpoly} Z"/>')
    for alt in range(0, 90, 15):
        rr = R * (90 - alt) / 90.0
        stroke = "var(--axis)" if alt == 0 else "var(--grid)"
        p.append(f'<circle cx="{cx}" cy="{cy}" r="{rr:.1f}" fill="none" '
                 f'stroke="{stroke}"/>')
        if alt:  # the 0° label would collide with "N"
            p.append(f'<text x="{cx+3}" y="{cy-rr-3:.1f}">{alt}°</text>')
    for az, lab in _COMPASS.items():
        if az == 360:
            continue
        x1, y1 = polar(az, 0)
        p.append(f'<line x1="{cx}" y1="{cy}" x2="{x1:.1f}" y2="{y1:.1f}" '
                 f'stroke="var(--grid)"/>')
        lx, ly = cx + (R + 14) * math.sin(math.radians(az)), \
            cy - (R + 14) * math.cos(math.radians(az))
        p.append(f'<text x="{lx:.1f}" y="{ly+4:.1f}" text-anchor="middle" '
                 f'style="fill:var(--text-primary)">{lab}</text>')
    p.append('<g class="pts-samples">')
    for s in samples:
        x, y = polar(s.azimuth, s.altitude)
        p.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" '
                 f'fill="var(--sample)" fill-opacity="0.45"/>')
    p.append('</g><g class="pts-rejected">')
    for s in rejected:
        x, y = polar(s.azimuth, s.altitude)
        p.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" '
                 f'fill="var(--series-2)" stroke="var(--surface-1)" '
                 f'stroke-width="1.5"/>')
    p.append('</g>')
    p.append(f'<polygon points="{hpoly}" fill="none" stroke="var(--series-1)" '
             f'stroke-width="2" stroke-linejoin="round"/>')
    p.append(f'<line id="sxh" x1="{cx}" y1="{cy}" stroke="var(--text-secondary)" '
             f'stroke-width="1" stroke-dasharray="3 3" visibility="hidden"/>')
    p.append(f'<circle id="sxd" r="5" fill="var(--series-1)" '
             f'stroke="var(--surface-1)" stroke-width="2" visibility="hidden"/>')
    p.append(f'<circle id="ssel" r="5" fill="none" stroke="var(--text-primary)" '
             f'stroke-width="1.5" visibility="hidden"/>')
    p.append(f'<circle id="shit" cx="{cx}" cy="{cy}" r="{R+12:.1f}" '
             f'fill="transparent"/>')
    p.append("</svg>")
    polar_svg = "\n".join(p)

    # ---- Page ------------------------------------------------------------
    measured = [h for a, h in points]
    covered = 360.0 - sum((b - a) % 360.0 for a, b in gaps)
    stats = [
        (f"{len(samples)}", "samples used"),
        (f"{len(rejected)}", "samples rejected"),
        (f"{max(measured):.1f}°" if measured else "–", "highest horizon"),
        (f"{min(measured):.1f}°" if measured else "–", "lowest horizon"),
        (f"{covered:.0f}°", "of 360° azimuth measured"),
    ]
    legend = [
        '<span><i style="width:18px;height:2px;background:var(--series-1)">'
        '</i>Horizon</span>',
        f'<label class="tog"><input type="checkbox" id="show-samples"'
        f'{"" if hide_samples else " checked"}><i style="width:7px;height:7px;'
        f'border-radius:50%;background:var(--sample);opacity:.6"></i>'
        f'Samples</label>',
    ]
    if rejected:
        legend.append(
            f'<label class="tog"><input type="checkbox" id="show-rejected"'
            f'{"" if hide_samples else " checked"}><i style="width:8px;'
            f'height:8px;border-radius:50%;background:var(--series-2)"></i>'
            f'Rejected</label>')
    if gaps:
        legend.append('<span><i style="width:14px;height:10px;'
                      'background:var(--gap);border:1px solid var(--grid)">'
                      '</i>No data (interpolated)</span>')
    rows = "".join(f"<tr><td>{a:.2f}</td><td>{h:.2f}</td></tr>"
                   for a, h in points)
    warn_html = "".join(f'<p class="warn">⚠ {esc(w)}</p>' for w in warnings)
    js_data = json.dumps([[round(a, 3), round(h, 3)] for a, h in line_pts])
    sources = list(dict.fromkeys(s.source for s in samples + rejected))
    js_samples = json.dumps(
        [[round(s.azimuth, 2), round(s.altitude, 2),
          s.time.strftime("%H:%M:%S") if s.time else "",
          sources.index(s.source), rej]
         for rej, group in ((0, samples), (1, rejected)) for s in group])
    js_sources = json.dumps(sources)

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><style>{_PLOT_CSS}</style></head>
<body><div class="viz-root">
<h1>{esc(title)}</h1><p class="sub">{esc(subtitle)}</p>
<div class="stats">{"".join(f'<div class="stat"><b>{v}</b><span>{esc(k)}</span></div>' for v, k in stats)}</div>
<div class="legend">{"".join(legend)}</div>
<div class="row">
 <div class="panel"><h2>Altitude by azimuth</h2>{cart_svg}<div class="tip" id="tip"></div></div>
 <div class="panel" style="width:{P}px"><h2>Sky view</h2>{polar_svg}<div class="tip" id="stip"></div>
  <p class="cap">Zenith at centre, horizon (0°) at the rim; north up, east right. Altitudes below 0° are drawn at the rim.</p></div>
</div>
{warn_html}
<details><summary>Horizon points (table)</summary>
<table><tr><th>Azimuth °</th><th>Altitude °</th></tr>{rows}</table></details>
</div>
<script>
(() => {{
  const pts = {js_data}, S = {js_samples}, SRC = {js_sources};
  const ml={ml}, pw={pw}, mt={mt}, ph={ph}, ylo={y_lo}, yhi={y_hi};
  const cx={cx}, cy={cy}, R={R:.3f};
  const $ = id => document.getElementById(id);
  const show = (el, on) => el.setAttribute('visibility', on ? 'visible' : 'hidden');
  const set = (el, attrs) => {{ for (const k in attrs) el.setAttribute(k, attrs[k]); }};
  const comp = ['N','NNE','NE','ENE','E','ESE','SE','SSE','S','SSW','SW','WSW','W','WNW','NW','NNW'];
  const compass = az => comp[Math.round(az / 22.5) % 16];
  function alt(az) {{
    for (let i = 1; i < pts.length; i++) {{
      const [a0,h0] = pts[i-1], [a1,h1] = pts[i];
      if (az <= a1) return a1 === a0 ? h0 : h0 + (az-a0)/(a1-a0)*(h1-h0);
    }}
    return pts[pts.length-1][1];
  }}
  // chart coordinates
  const cX = az => ml + az / 360 * pw;
  const cY = h => mt + (yhi - h) / (yhi - ylo) * ph;
  function sP(az, h) {{
    const r = R * (90 - Math.max(0, Math.min(90, h))) / 90, t = az * Math.PI / 180;
    return [cx + r * Math.sin(t), cy - r * Math.cos(t)];
  }}
  const cPts = S.map(s => [cX(s[0]), cY(s[1])]);
  const sPts = S.map(s => sP(s[0], s[1]));
  // Legend checkboxes show/hide the raw points; hidden points can't be hovered.
  const root = document.querySelector('.viz-root');
  const shown = {{0: true, 1: true}};
  [['show-samples', 'hide-samples', 0], ['show-rejected', 'hide-rejected', 1]]
    .forEach(([id, cls, k]) => {{
      const box = $(id);
      if (!box) return;
      const apply = () => {{ shown[k] = box.checked; root.classList.toggle(cls, !box.checked); }};
      box.addEventListener('change', apply); apply();
    }});
  const visible = i => shown[S[i][4]];
  function nearest(list, x, y, maxd, ok) {{
    let best = -1, bd = maxd * maxd;
    for (let i = 0; i < list.length; i++) {{
      if (ok && !ok(i)) continue;
      const dx = list[i][0] - x, dy = list[i][1] - y, d = dx*dx + dy*dy;
      if (d < bd) {{ bd = d; best = i; }}
    }}
    return best;
  }}
  function sampleHtml(i) {{
    if (i < 0) return '';
    const s = S[i];
    return `<br><span style="opacity:.7">Sample${{s[4] ? ' (rejected)' : ''}}:</span> `
      + `<b>${{s[0].toFixed(0)}}°</b> az, <b>${{s[1].toFixed(1)}}°</b> alt`
      + `<br><span style="opacity:.7">${{s[2]}} · ${{SRC[s[3]]}}</span>`;
  }}
  // Mark one azimuth on both charts; `sel` highlights a sample.
  function mark(az, sel) {{
    const h = alt(az), x = cX(az);
    set($('xh'), {{x1: x, x2: x}}); set($('xd'), {{cx: x, cy: cY(h)}});
    const [ex, ey] = sP(az, 0), [dx, dy] = sP(az, h);
    set($('sxh'), {{x2: ex, y2: ey}}); set($('sxd'), {{cx: dx, cy: dy}});
    ['xh','xd','sxh','sxd'].forEach(id => show($(id), true));
    if (sel >= 0) {{
      set($('csel'), {{cx: cPts[sel][0], cy: cPts[sel][1]}});
      set($('ssel'), {{cx: sPts[sel][0], cy: sPts[sel][1]}});
    }}
    show($('csel'), sel >= 0); show($('ssel'), sel >= 0);
    return h;
  }}
  function clear() {{
    ['xh','xd','sxh','sxd','csel','ssel'].forEach(id => show($(id), false));
    $('tip').style.display = 'none'; $('stip').style.display = 'none';
  }}
  // Position a tooltip next to the cursor, relative to the chart's panel
  // (SVG elements have no offsetTop, so measure against the panel instead).
  function place(tip, svg, px, py) {{
    const r = svg.getBoundingClientRect();
    const pr = svg.parentElement.getBoundingClientRect();
    tip.style.display = 'block';
    const left = r.left - pr.left + (px > r.width - 190 ? px - 190 : px + 14);
    tip.style.left = left + 'px';
    tip.style.top = (r.top - pr.top + py + 14) + 'px';
  }}
  function toView(svg, e) {{
    const r = svg.getBoundingClientRect(), k = svg.viewBox.baseVal.width / r.width;
    return [(e.clientX - r.left) * k, (e.clientY - r.top) * k, k,
            e.clientX - r.left, e.clientY - r.top];
  }}
  // Altitude chart
  const cart = $('cart');
  $('hit').addEventListener('mousemove', e => {{
    const [x, y, k, px, py] = toView(cart, e);
    const sel = nearest(cPts, x, y, 6, visible);
    const az = sel >= 0 ? S[sel][0] : Math.max(0, Math.min(360, (x - ml) / pw * 360));
    const h = mark(az, sel);
    $('tip').innerHTML = `Azimuth <b>${{az.toFixed(1)}}°</b> ${{compass(az)}}`
      + `<br>Horizon <b>${{h.toFixed(1)}}°</b>` + sampleHtml(sel);
    place($('tip'), cart, px, py);
  }});
  $('hit').addEventListener('mouseleave', clear);
  // Sky view
  const sky = $('sky');
  $('shit').addEventListener('mousemove', e => {{
    const [x, y, k, px, py] = toView(sky, e);
    const sel = nearest(sPts, x, y, 6, visible);
    const dx = x - cx, dy = cy - y, r = Math.hypot(dx, dy);
    const az = sel >= 0 ? S[sel][0] : (Math.atan2(dx, dy) * 180 / Math.PI + 360) % 360;
    const h = mark(az, sel);
    const cur = 90 - Math.min(r, R) / R * 90;
    const state = cur > h ? 'clear' : 'blocked';
    $('stip').innerHTML = `Azimuth <b>${{az.toFixed(1)}}°</b> ${{compass(az)}}`
      + `<br>Horizon <b>${{h.toFixed(1)}}°</b>${{h < 0 ? ' (below 0°)' : ''}}`
      + `<br>Cursor <b>${{cur.toFixed(1)}}°</b> alt, ${{state}}` + sampleHtml(sel);
    place($('stip'), sky, px, py);
  }});
  $('shit').addEventListener('mouseleave', clear);
}})();
</script></body></html>
"""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Convert Theodolite CSV exports into a NINA/Stellarium "
                    "horizon file (.hrz/.ghrz).")
    p.add_argument("inputs", nargs="+", type=Path,
                   help="one or more Theodolite CSV files to merge")
    p.add_argument("-o", "--output", default="horizon.ghrz",
                   help="output file, or '-' for stdout (default: %(default)s)")
    p.add_argument("-m", "--merge", choices=("max", "min"), default="max",
                   help="how to merge readings that fall in the same azimuth "
                        "bin (default: %(default)s)")
    p.add_argument("-r", "--resolution", type=float, default=1.0,
                   help="azimuth bin width in degrees (default: %(default)s)")
    p.add_argument("-s", "--smooth", type=float, default=0.0, metavar="DEG",
                   help="smooth the horizon with a moving window this many "
                        "degrees wide to remove hand-held jitter (default: off)")
    p.add_argument("--smooth-method", choices=("median", "mean"),
                   default="median",
                   help="smoothing filter; median keeps edges sharper, mean "
                        "is softer (default: %(default)s)")
    p.add_argument("--max-heading-step", type=float, default=None,
                   metavar="DEG",
                   help="drop samples whose heading jumps more than DEG from "
                        "the previous sample (compass glitches); e.g. 10")
    p.add_argument("-x", "--exclude", type=parse_time_window,
                   action="append", default=[], metavar="[FILE@]START-END",
                   help="drop samples recorded between two times of day, "
                        "e.g. 10:24:46-10:24:49; prefix with a file name "
                        "(e.g. 'CDK14 Interior@...') to limit it to one "
                        "input. Repeatable")
    p.add_argument("--fill-gaps", type=float, default=10.0, metavar="DEG",
                   help="within each file, interpolate across gaps up to DEG "
                        "wide before merging files; wider gaps are left for "
                        "other files to fill (0 disables; default: "
                        "%(default)s)")
    p.add_argument("-b", "--bridge", type=float, default=15.0, metavar="DEG",
                   help="interpolate along each sweep between consecutive "
                        "samples up to DEG apart, so skipped bins are filled "
                        "(0 disables; default: %(default)s)")
    p.add_argument("-p", "--plot", metavar="FILE.html", default=None,
                   help="also write an HTML visualization of the samples and "
                        "the resulting horizon")
    p.add_argument("--hide-samples", action="store_true",
                   help="open the --plot chart with the raw sample points "
                        "hidden (they can still be switched on in the chart)")
    p.add_argument("--no-close", action="store_true",
                   help="do not add wrap-around points at azimuth 0 and 360")
    p.add_argument("--decimals", type=int, default=2,
                   help="decimal places in the output (default: %(default)s)")
    p.add_argument("-q", "--quiet", action="store_true",
                   help="suppress the summary printed to stderr")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not 0 < args.resolution <= 90:
        print("error: --resolution must be between 0 and 90", file=sys.stderr)
        return 2

    def log(msg: str) -> None:
        if not args.quiet:
            print(msg, file=sys.stderr)

    warnings: list[str] = []

    def warn(msg: str) -> None:
        warnings.append(msg)
        print(f"warning: {msg}", file=sys.stderr)

    samples: list[Sample] = []
    rejected: list[Sample] = []
    for path in args.inputs:
        try:
            file_samples = read_theodolite_csv(path, warn)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        log(f"{path.name}: {len(file_samples)} samples")
        samples += file_samples

    if not samples:
        print("error: no usable samples found", file=sys.stderr)
        return 1

    if args.exclude:
        samples, excluded = exclude_time_windows(samples, args.exclude)
        rejected += excluded
        log(f"time-window exclusion: dropped {len(excluded)} samples")

    if args.max_heading_step is not None:
        samples, spikes = reject_heading_spikes(samples,
                                                args.max_heading_step)
        rejected += spikes
        log(f"heading-spike filter: dropped {len(spikes)} samples")

    # Bin each file separately and close its own short gaps before
    # combining, so a pause in one recording is not filled by another
    # file's (possibly much lower) values.
    per_file = []
    for src in dict.fromkeys(s.source for s in samples):
        fb = merge_into_bins([s for s in samples if s.source == src],
                             args.resolution, args.merge, bridge=args.bridge)
        per_file.append(fill_short_gaps(fb, args.resolution, args.fill_gaps))
    bins = combine_bins(per_file, args.merge)
    raw_bin_count = len(bins)
    bins = smooth_bins(bins, args.resolution, args.smooth, args.smooth_method)
    points = to_points(bins, args.resolution, close=not args.no_close)

    spread = location_spread_m(samples)
    if spread > 25:
        warn(f"GPS positions span up to {spread:.0f} m from their mean; "
             f"were all sweeps taken from the same spot?")

    gaps = find_gaps(bins, args.resolution, min_gap=max(10.0, 3 * args.resolution))
    for a, b in gaps:
        warn(f"no data between azimuth {a:.1f} and {b:.1f}; "
             f"the horizon is interpolated across it")

    header = [
        "Horizon generated by theodolite2hrz.py",
        "Sources: " + ", ".join(p.name for p in args.inputs),
        f"Merge: {args.merge}, resolution: {args.resolution} deg"
        + (f", smoothing: {args.smooth_method} over {args.smooth} deg"
           if args.smooth > 0 else ""),
    ]
    text = format_horizon(points, header, args.decimals)

    if args.output == "-":
        sys.stdout.write(text)
    else:
        Path(args.output).write_text(text, encoding="utf-8")
        log(f"wrote {len(points)} points ({raw_bin_count} measured bins "
            f"from {len(samples)} samples) to {args.output}")

    if args.plot:
        title = "Horizon: " + ", ".join(p.stem for p in args.inputs)
        page = render_plot_html(points, samples, rejected, gaps, title,
                                header[2], warnings,
                                hide_samples=args.hide_samples)
        Path(args.plot).write_text(page, encoding="utf-8")
        log(f"wrote visualization to {args.plot}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
