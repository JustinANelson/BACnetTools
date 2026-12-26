"""Standalone, offline-capable HTML diagnostic report generator (pure domain module).

Zero external dependencies or CDN links; embeds crisp CSS and inline SVG charts.
"""

from __future__ import annotations

import html


def _esc(val) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _svg_timeline(timeline: list[dict], is_bip: bool) -> str:
    if not timeline:
        return '<p class="muted">No timeline buckets recorded.</p>'
    w, h = 760, 190
    pad_l, pad_r, pad_t, pad_b = 44, 16, 16, 28
    pw = w - pad_l - pad_r
    ph = h - pad_t - pad_b

    vals = [
        float(row.get("packets" if is_bip else "utilization_pct") or 0.0)
        for row in timeline
    ]
    errs = [int(row.get("errors") or 0) for row in timeline]
    max_v = max(vals) if vals else 1.0
    if not is_bip:
        max_v = max(100.0, max_v)
    if max_v <= 0:
        max_v = 1.0

    n = len(timeline)
    bar_w = max(2.0, pw / max(1, n) - 1.5)
    bars: list[str] = []
    err_marks: list[str] = []
    for i, v in enumerate(vals):
        x = pad_l + (i * pw / max(1, n))
        bh = (v / max_v) * ph
        y = pad_t + ph - bh
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(1.0, bh):.1f}" '
            f'fill="var(--live)"/>'
        )
        if errs[i] > 0:
            err_marks.append(
                f'<circle cx="{x + bar_w / 2:.1f}" cy="{pad_t + 6:.1f}" r="4.5" fill="var(--bad)" stroke="var(--panel)" stroke-width="1.5"/>'
            )

    t_start = timeline[0].get("t_s", 0)
    t_end = timeline[-1].get("t_s", 0)
    y_label = "Packets/s" if is_bip else "Bus Util %"
    return (
        f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Timeline chart" '
        f'style="width:100%;height:auto;max-height:220px;display:block">'
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}" stroke="var(--line)"/>'
        f'<line x1="{pad_l}" y1="{pad_t + ph}" x2="{w - pad_r}" y2="{pad_t + ph}" stroke="var(--line)"/>'
        f'<text x="4" y="{pad_t + 10}" font-size="11" fill="var(--mute)">{max_v:.0f}</text>'
        f'<text x="4" y="{pad_t + ph}" font-size="11" fill="var(--mute)">0</text>'
        f'<text x="{pad_l}" y="{h - 6}" font-size="11" fill="var(--mute)">{t_start}s ({y_label})</text>'
        f'<text x="{w - pad_r}" y="{h - 6}" font-size="11" text-anchor="end" fill="var(--mute)">{t_end}s</text>'
        + "".join(bars)
        + "".join(err_marks)
        + "</svg>"
    )


def render_html_report(result: dict) -> str:
    """Render a self-contained HTML5 diagnostic report for MS/TP or BACnet/IP results."""
    is_bip = result.get("protocol") == "bacnet-ip" or "bvlc" in result
    proto_label = "BACnet/IP (Annex J)" if is_bip else "BACnet MS/TP (RS-485)"
    label = result.get("label") or "Capture"
    s = result.get("summary") or {}
    findings = result.get("findings") or []

    if is_bip:
        tr = result.get("traffic") or {}
        lat = (tr.get("app_latency_ms") or {}).get("p95")
        kpis = [
            ("Packets", s.get("packets", 0)),
            ("Duration", f"{s.get('duration_s', 0)} s"),
            ("Rate", f"{s.get('packets_per_s', 0)} pkt/s"),
            ("Broadcasts", f"{s.get('broadcast_pct', 0)}%"),
            ("Devices", s.get("devices", 0)),
            ("App p95", f"{lat} ms" if lat is not None else "-"),
            ("Unanswered", tr.get("unanswered_requests", 0)),
            ("Malformed BVLC", s.get("malformed_bvlc", 0)),
        ]
    else:
        tok = result.get("token") or {}
        rot = (tok.get("rotation_ms") or {}).get("p95")
        kpis = [
            ("Frames", s.get("frames", 0)),
            ("Duration", f"{s.get('duration_s', 0)} s"),
            ("Bus Util", f"{s.get('utilization_pct', 0)}%"),
            ("CRC Errors", f"{s.get('crc_error_pct', 0)}%"),
            ("Masters", len(s.get("masters") or [])),
            ("Token Rot p95", f"{rot} ms" if rot is not None else "-"),
            ("Failed Passes", tok.get("failed_passes", 0)),
            ("Findings", len(findings)),
        ]

    kpi_html = "".join(
        f'<div class="kpi"><span class="k">{_esc(k)}</span><b class="v">{_esc(v)}</b></div>'
        for k, v in kpis
    )

    if findings:
        f_rows = "".join(
            f'<tr><td><span class="pill {_esc(f.get("severity", "info"))}">{_esc(f.get("severity", "info").upper())}</span></td>'
            f'<td><code>{_esc(f.get("code", ""))}</code></td>'
            f'<td>{_esc(f.get("message") or f.get("summary") or "")}</td>'
            f'<td>{_esc(", ".join(str(n) for n in (f.get("nodes") or [])))}</td></tr>'
            for f in findings
        )
        findings_html = (
            "<table><thead><tr><th>Severity</th><th>Code</th><th>Summary</th><th>Nodes</th></tr></thead>"
            f"<tbody>{f_rows}</tbody></table>"
        )
    else:
        findings_html = '<p class="ok-box">No issues detected.</p>'

    groups = result.get("groups") or {}
    if groups:
        g_rows = ""
        for gname, g in groups.items():
            lat = ((g.get("app_latency_ms") or {}).get("p95"))
            lat_txt = f"{lat} ms" if lat is not None else "-"
            if is_bip:
                g_rows += (
                    f"<tr><td>{_esc(gname)}</td><td>{len(g.get('endpoints') or [])}</td>"
                    f"<td>{g.get('packets_tx', 0)}</td><td>{g.get('requests', 0)}</td>"
                    f"<td>{g.get('errors', 0)}</td><td>{g.get('unanswered_pct', 0)}%</td><td>{lat_txt}</td></tr>"
                )
            else:
                g_rows += (
                    f"<tr><td>{_esc(gname)}</td><td>{len(g.get('nodes') or [])}</td>"
                    f"<td>{g.get('frames_sent', 0)}</td><td>{g.get('der_received', 0)}</td>"
                    f"<td>{g.get('postponed_pct', 0)}%</td><td>{g.get('failed_pass_pct', 0)}%</td><td>{lat_txt}</td></tr>"
                )
        hdr = (
            "<tr><th>Group</th><th>Endpoints</th><th>TX Pkts</th><th>Requests</th><th>Errors</th><th>Unanswered</th><th>App p95</th></tr>"
            if is_bip else
            "<tr><th>Group</th><th>Nodes</th><th>Frames</th><th>DER</th><th>Postponed</th><th>Failed Pass</th><th>App p95</th></tr>"
        )
        groups_html = f"<table><thead>{hdr}</thead><tbody>{g_rows}</tbody></table>"
    else:
        groups_html = '<p class="muted">No groups.</p>'

    devices = result.get("devices") or {}
    if devices:
        d_rows = ""
        for key, d in sorted(devices.items(), key=lambda kv: int(kv[0])):
            if is_bip:
                addr = f"{d.get('ip', '')}:{d.get('port', '')}"
                inst = d.get("instance", key)
                dup = " (DUPLICATE)" if d.get("duplicate") else ""
                d_rows += f"<tr><td>Device,{_esc(inst)}{dup}</td><td>{_esc(addr)}</td><td>{_esc(d.get('vendor'))} ({_esc(d.get('vendor_id'))})</td></tr>"
            else:
                d_rows += f"<tr><td>Device,{_esc(d.get('instance'))}</td><td>MAC {_esc(key)}</td><td>{_esc(d.get('vendor'))} ({_esc(d.get('vendor_id'))})</td></tr>"
        devices_html = (
            "<table><thead><tr><th>Device</th><th>Address</th><th>Vendor</th></tr></thead>"
            f"<tbody>{d_rows}</tbody></table>"
        )
    else:
        devices_html = '<p class="muted">No I-Am device announcements observed.</p>'

    svg = _svg_timeline(result.get("timeline") or [], is_bip)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>BACnetTools Report - {_esc(label)}</title>
<style>
:root{{color-scheme:light dark;--panel:light-dark(#fcfcfb,#2a2e2b);--ink:light-dark(#1b1e1c,#eceeea);--mute:light-dark(#565c57,#abb2ab);--line:light-dark(#c6cac3,#444a45);--live:light-dark(#23566e,#8cc7de);--livebg:light-dark(#d6e5eb,#203f4b);--bad:light-dark(#b3141b,#ff9a91);--badbg:light-dark(#fadad7,#522725);--warn:light-dark(#933800,#ffb780);--warnbg:light-dark(#ffdfc4,#4f3018);--ok:light-dark(#17653a,#86d8a0);--okbg:light-dark(#d6ebda,#22432e)}}
*{{box-sizing:border-box}}
body{{margin:0;padding:24px;background:var(--panel);color:var(--ink);font:14.5px/1.5 Bahnschrift,"DIN Alternate","Roboto","Segoe UI",system-ui,sans-serif}}
.wrap{{max-width:1100px;margin:0 auto;display:grid;gap:28px}}
header{{border-bottom:3px solid var(--ink);padding-bottom:12px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px;align-items:end}}
h1{{margin:0;font-size:28px;line-height:1.15}} .sub{{color:var(--mute);font-size:13px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:16px}}
.kpi .k{{display:block;color:var(--mute)}}
.kpi .v{{font-size:26px;font-variant-numeric:tabular-nums}}
.card{{overflow-x:auto}}
.card h2{{margin:0 0 10px;font-size:18px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line)}}
th{{font-weight:400;color:var(--mute)}}
.pill{{display:inline-block;padding:1px 7px;border-radius:2px;font-weight:600}}
.pill.critical{{background:var(--badbg);color:var(--bad)}}
.pill.warn{{background:var(--warnbg);color:var(--warn)}}
.pill.info{{background:var(--livebg);color:var(--live)}}
.ok-box{{padding:10px 14px;background:var(--okbg);color:var(--ok);margin:0;font-weight:600}}
.muted{{color:var(--mute);margin:0}}
code{{font-family:ui-monospace,Consolas,monospace;font-size:12px}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{_esc(label)}</h1>
      <div class="sub">{_esc(proto_label)} Diagnostic Report</div>
    </div>
    <div class="sub">Generated offline by BACnetTools</div>
  </header>
  <section class="kpis">{kpi_html}</section>
  <section class="card"><h2>Traffic &amp; Error Timeline</h2>{svg}</section>
  <section class="card"><h2>Diagnostic Findings</h2>{findings_html}</section>
  <section class="card"><h2>Vendor / Group Summary</h2>{groups_html}</section>
  <section class="card"><h2>Discovered Devices (I-Am)</h2>{devices_html}</section>
</div>
</body>
</html>
"""
