"""Pure trend rules and charts (domain module): no I/O, no clocks.

A trend is a list of samples `{"t": seconds from the start, "ts": local time, "v": [one value per point]}`.
A value is None when the point could not be read. Each point gets its own chart on a
shared time axis, because temperatures, airflow and positions do not share a scale.
"""

from __future__ import annotations

import math

from .html_report import _esc
from .pointlist import _csv, _number, format_address

MAX_POINTS = 12
MAX_SAMPLES = 20000
BUCKETS = 300  # more columns than this cannot be told apart
STATE_TYPES = frozenset({"BI", "BO", "BV", "MSI", "MSO", "MSV"})


def clean_trend(raw: dict) -> dict:
    """Check what the tech asked for: `name`, `points`, `every` in seconds and `minutes`."""
    points = list(dict.fromkeys(str(p) for p in raw.get("points") or []))
    if not points:
        raise ValueError("choose at least one point")
    if len(points) > MAX_POINTS:
        raise ValueError(f"choose at most {MAX_POINTS} points")
    every, minutes = _number(raw.get("every")), _number(raw.get("minutes"))
    if every is None or not 2 <= every <= 3600:
        raise ValueError("read the points every 2 to 3600 seconds")
    if minutes is None or not 0 < minutes <= 7 * 24 * 60:
        raise ValueError("record for up to 7 days")
    if minutes * 60 / every > MAX_SAMPLES:
        raise ValueError("that is too many readings, so read the points less often")
    return {"name": " ".join(str(raw.get("name") or "").split())[:80] or "Trend", "points": points, "every": every, "minutes": minutes}


def clean_value(value: object) -> float | int | None:
    """A reading as a plain number. Controllers send 32-bit reals, so 72.4 arrives as 72.4000015."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    return float(f"{value:.7g}") if isinstance(value, float) and math.isfinite(value) else None


def trend_point(point: dict) -> dict:
    """What a trend keeps about a point, so it still reads right after the list is revised."""
    return {**{f: point.get(f) for f in ("id", "controller", "name", "units", "obj_type")}, "address": format_address(point)}


def stats(values: list, kind: str | None) -> str:
    seen = [v for v in values if v is not None]
    missed = len(values) - len(seen)
    if not seen:
        return "no readings"
    if kind in STATE_TYPES:
        changes = sum(a != b for a, b in zip(seen, seen[1:]))
        text = f"changed {changes} time{'' if changes == 1 else 's'}, last {seen[-1]:g}"
    else:
        text = f"low {min(seen):.6g}, high {max(seen):.6g}, average {sum(seen) / len(seen):.4g}, last {seen[-1]:.6g}"
    return text + (f", {missed} missed" if missed else "")


def _segments(times: list[float], values: list, every: float) -> list[list[tuple[float, float]]]:
    """Runs of readings without a gap. A line across a gap would invent data."""
    out: list[list[tuple[float, float]]] = []
    last = None
    for t, v in zip(times, values):
        if v is None:
            last = None
            continue
        if last is None or t - last > max(every * 2.5, every + 10):
            out.append([])
        out[-1].append((t, v))
        last = t
    return out


def _thin(seg: list[tuple[float, float]], span: float) -> list[tuple[float, float]]:
    """Keep the lowest and highest reading of each column, so short spikes still show."""
    if len(seg) <= 2 * BUCKETS:
        return seg
    cols: dict[int, list[tuple[float, float]]] = {}
    for p in seg:
        cols.setdefault(int(p[0] / span * BUCKETS), []).append(p)
    keep = {p for col in cols.values() for p in (min(col, key=lambda x: x[1]), max(col, key=lambda x: x[1]))}
    keep |= {seg[0], seg[-1]}
    return [p for p in seg if p in keep]


def _clock(started: str, offset: float) -> str:
    h, m, s = (int(x) for x in started[11:19].split(":"))
    total = (h * 3600 + m * 60 + s + int(offset)) % 86400
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _panel(point: dict, times: list[float], values: list, every: float, span: float) -> str:
    seen = [v for v in values if v is not None]
    lo, hi = (min(seen), max(seen)) if seen else (0, 1)
    flat = hi - lo < 0.005 * max(abs(hi), abs(lo), 1)  # sensor noise should not look like a swing
    middle, half = (hi + lo) / 2, max(abs(hi) * 0.05, 0.5) if flat else (hi - lo) * 0.55
    bottom, top = middle - half, middle + half
    path = []
    for seg in _segments(times, values, every):
        for n, (t, v) in enumerate(_thin(seg, span)):
            x, y = 1000 * t / span, 100 * (top - v) / (top - bottom)
            if n == 0:
                path.append(f"M{x:.1f} {y:.1f}h.01")  # a single reading still shows as a dot
            elif point.get("obj_type") in STATE_TYPES:
                path.append(f"H{x:.1f}V{y:.1f}")  # a state holds until it changes
            else:
                path.append(f"L{x:.1f} {y:.1f}")
    title = f"{point['controller']} {point['name']}"
    summary = stats(values, point.get("obj_type"))
    units = f" ({point['units']})" if point.get("units") else ""
    if flat:
        scale = f'<span class="mid">{middle:.4g}</span>' if seen else ""
    else:
        scale = f'<span class="hi">{hi:.5g}</span><span class="lo">{lo:.5g}</span>'
    return (
        f'<figure class="trend"><figcaption><b>{_esc(title)}</b>{_esc(units)} <span>{_esc(summary)}</span></figcaption>'
        f'<div class="trend-plot">{scale}'
        f'<svg viewBox="0 0 1000 100" preserveAspectRatio="none" role="img" aria-label="{_esc(title)}: {_esc(summary)}">'
        f'<path class="grid" d="M0 0H1000M0 50H1000M0 100H1000"/><path class="line" d="{"".join(path)}"/></svg></div></figure>'
    )


def trend_html(trend: dict, samples: list[dict]) -> str:
    """The charts for one trend, for both the Trends tab and the report."""
    if not samples:
        return '<p class="muted">No readings yet.</p>'
    times = [s["t"] for s in samples]
    span = max(times[-1], 1)
    panels = "".join(
        _panel(p, times, [s["v"][i] for s in samples], trend["every"], span) for i, p in enumerate(trend["points"]))
    ticks = "".join(f"<span>{_clock(samples[0]['ts'], (span - times[0]) * f)}</span>" for f in (0, 0.5, 1))
    return f'<div class="trends">{panels}<div class="trend-axis">{ticks}</div></div>'


def trend_csv(trend: dict, samples: list[dict]) -> str:
    rows = [["Time", *(f"{p['controller']} {p['name']}" + (f" ({p['units']})" if p.get("units") else "") for p in trend["points"])]]
    return _csv(rows + [[s["ts"], *s["v"]] for s in samples])
