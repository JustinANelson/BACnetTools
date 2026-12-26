"""Command line entry point: python -m bacnet_tools <command> ..."""

from __future__ import annotations

import argparse
import json
import queue
import sys
import time
from pathlib import Path

from . import bacnet
from .bip.analysis import BipAnalysisConfig, analyze_bip
from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.compare import compare_bip, render_bip_compare
from .bip.report import bip_packets_csv, bip_timeline_csv, render_bip_text
from .bip.scenarios import BIP_SCENARIOS
from .bip.sim import simulate_bip
from .device import OBJECT_TYPE_BY_NAME, PROP_PRESENT_VALUE
from .ledger import hold_minutes
from .mstp.analysis import AnalysisConfig, analyze
from .mstp.compare import compare, render_compare
from .mstp.report import frames_csv, render_text, timeline_csv
from .mstp.scenarios import SCENARIOS as MSTP_SCENARIOS
from .mstp.sim import simulate
from .pcapio import CaptureError, read_capture, write_bip_pcap, write_pcap


def parse_ranges(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            out += range(int(lo), int(hi) + 1)
        else:
            out.append(int(part))
    bad = [m for m in out if not 0 <= m <= 254]
    if bad:
        raise ValueError(f"MAC out of range 0-254: {bad}")
    return out


def parse_groups(specs: list[str]) -> dict[int, str]:
    groups: dict[int, str] = {}
    for spec in specs:
        name, _, ranges = spec.partition("=")
        if not name or not ranges:
            raise ValueError(f"bad --group '{spec}', expected NAME=1-20,25")
        for mac in parse_ranges(ranges):
            groups[mac] = name
    return groups


def parse_ip_groups(specs: list[str]) -> dict[str, str]:
    groups: dict[str, str] = {}
    for spec in specs:
        name, _, ips = spec.partition("=")
        if not name or not ips:
            raise ValueError(f"bad --group '{spec}', expected NAME=IP1,IP2")
        for ip in ips.split(","):
            ip = ip.strip()
            if ip:
                groups[ip] = name
    return groups


def parse_vendor_map(specs: list[str]) -> dict[int, str]:
    names = dict(bacnet.VENDOR_NAMES)
    for spec in specs:
        vid, _, name = spec.partition("=")
        if not name:
            raise ValueError(f"bad --vendor-map '{spec}', expected ID=Name")
        names[int(vid)] = name
    return names


def _parse_obj_type(val: str) -> int:
    s = val.strip().lower()
    if s.isdigit():
        return int(s)
    if s in OBJECT_TYPE_BY_NAME:
        return OBJECT_TYPE_BY_NAME[s]
    raise ValueError(f"unknown object type: {val}")


def _parse_dadr(spec: str | None) -> bytes:
    if not spec:
        return b""
    s = spec.strip()
    if s.isdigit():
        return bytes([int(s)])
    return bytes.fromhex(s.replace(":", "").replace("-", ""))


def _add_analysis_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--proto", choices=("auto", "mstp", "ip"), default="auto",
                   help="capture protocol (default auto-detect from link type)")
    p.add_argument("--baud", type=int, default=38400, help="MS/TP trunk baud rate (default 38400)")
    p.add_argument("--ts-ref", choices=("start", "end"), default="start",
                   help="whether MS/TP capture timestamps mark frame start or end")
    p.add_argument("--group", action="append", default=[], metavar="NAME=TARGETS",
                   help="assign MACs (e.g. Siemens=1-20) or IPs to a comparison group (repeatable)")
    p.add_argument("--vendor-map", action="append", default=[], metavar="ID=NAME",
                   help="add/override a BACnet vendor id name, e.g. 140=Viconics (repeatable)")


def _mstp_config(args) -> AnalysisConfig:
    return AnalysisConfig(baud=args.baud, ts_ref=args.ts_ref, groups=parse_groups(args.group),
                          vendor_names=parse_vendor_map(args.vendor_map))


def _bip_config(args) -> BipAnalysisConfig:
    return BipAnalysisConfig(groups=parse_ip_groups(args.group), vendor_names=parse_vendor_map(args.vendor_map))


def _load_result(path: str, args) -> dict:
    if path.lower().endswith(".json"):
        r = json.loads(Path(path).read_text(encoding="utf-8"))
        if "protocol" not in r:
            r["protocol"] = "bacnet-ip" if "bvlc" in r else "mstp"
        return r
    cap = read_capture(path, proto=args.proto)
    lbl = Path(path).name
    if cap.protocol == "bacnet-ip":
        return analyze_bip(cap.packets, _bip_config(args), label=lbl)
    return analyze(cap.frames, _mstp_config(args), label=lbl)


# --- Top-level unified commands ---------------------------------------------

def cmd_analyze(args) -> int:
    cap = read_capture(args.capture, proto=args.proto)
    lbl = args.label or Path(args.capture).name
    if cap.protocol == "bacnet-ip":
        result = analyze_bip(cap.packets, _bip_config(args), label=lbl)
        result["non_bacnet_packets"] = cap.non_bacnet_packets
        if args.json:
            Path(args.json).write_text(json.dumps(result, indent=1), encoding="utf-8")
        if args.timeline_csv:
            Path(args.timeline_csv).write_text(bip_timeline_csv(result), encoding="utf-8")
        sys.stdout.write(render_bip_text(result))
    else:
        result = analyze(cap.frames, _mstp_config(args), label=lbl)
        result["skipped_records"] = cap.skipped_records
        if args.json:
            Path(args.json).write_text(json.dumps(result, indent=1), encoding="utf-8")
        if args.timeline_csv:
            Path(args.timeline_csv).write_text(timeline_csv(result), encoding="utf-8")
        sys.stdout.write(render_text(result))
        if cap.skipped_records:
            print(f"note: {cap.skipped_records} records were not decodable as MS/TP frames")
    return 1 if any(f["severity"] == "critical" for f in result["findings"]) and args.strict else 0


def cmd_compare(args) -> int:
    ra = _load_result(args.a, args)
    rb = _load_result(args.b, args)
    if ra.get("protocol") != rb.get("protocol"):
        raise ValueError(f"cannot compare {ra.get('protocol')} with {rb.get('protocol')}")
    if ra.get("protocol") == "bacnet-ip":
        sys.stdout.write(render_bip_compare(compare_bip(ra, rb)))
    else:
        sys.stdout.write(render_compare(compare(ra, rb)))
    return 0


def cmd_simulate(args) -> int:
    if args.scenario in MSTP_SCENARIOS:
        cfg = MSTP_SCENARIOS[args.scenario](seed=args.seed, duration_s=args.duration)
        frames = simulate(cfg)
        write_pcap(args.out, frames)
        print(f"wrote {len(frames)} MS/TP frames to {args.out} (scenario={args.scenario}, seed={args.seed})")
    else:
        cfg = BIP_SCENARIOS[args.scenario](seed=args.seed, duration_s=args.duration)
        pkts = simulate_bip(cfg)
        write_bip_pcap(args.out, pkts)
        print(f"wrote {len(pkts)} BACnet/IP packets to {args.out} (scenario={args.scenario}, seed={args.seed})")
    return 0


def cmd_csv(args) -> int:
    cap = read_capture(args.capture, proto=args.proto)
    if cap.protocol == "bacnet-ip":
        Path(args.out).write_text(bip_packets_csv(cap.packets), encoding="utf-8")
    else:
        Path(args.out).write_text(frames_csv(cap.frames), encoding="utf-8")
    return 0


def cmd_doctor(args) -> int:
    from .doctor import render_doctor_text, run_doctor

    info = run_doctor()
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        sys.stdout.write(render_doctor_text(info))
    return 0


def cmd_report(args) -> int:
    from .html_report import render_html_report

    cap = read_capture(args.capture, proto=args.proto)
    lbl = args.label or Path(args.capture).name
    if cap.protocol == "bacnet-ip":
        result = analyze_bip(cap.packets, _bip_config(args), label=lbl)
    else:
        result = analyze(cap.frames, _mstp_config(args), label=lbl)
    Path(args.out).write_text(render_html_report(result), encoding="utf-8")
    print(f"wrote HTML report to {args.out}")
    return 0


def _saved_ledger():
    """The user's on-disk override ledger, with a reminder if earlier overrides are still active."""
    from .ledger_store import PersistentOverrideLedger

    ledger = PersistentOverrideLedger()
    count = len(ledger.active())
    if ledger.error:
        print(f"warning: {ledger.error}", file=sys.stderr)
    elif count:
        print(f"note: {count} override(s) from earlier sessions are still marked active", file=sys.stderr)
    return ledger


def _print_warnings(warnings: list[str]) -> None:
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)


def cmd_ui(args) -> int:
    from .web import make_server

    srv = make_server(
        None, args.host, args.http_port, read_only=bool(getattr(args, "read_only", False)), ledger=_saved_ledger()
    )
    url = f"http://{args.host}:{srv.server_address[1]}/"
    mode_tag = " [READ-ONLY]" if getattr(args, "read_only", False) else ""
    print(f"BACnetTools Engineering Workbench{mode_tag} on {url}  (Ctrl+C to stop)", file=sys.stderr)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        if hasattr(srv, "workbench_mgr"):
            srv.workbench_mgr.stop_session()
        srv.server_close()
    return 0


# --- Field-tech top-level shortcuts -----------------------------------------

def cmd_scan(args) -> int:
    ns = argparse.Namespace(
        bind="0.0.0.0", port=DEFAULT_BIP_PORT, broadcast=args.broadcast, target_port=args.port,
        bbmd=args.bbmd, low=None, high=None, timeout=args.timeout,
        vendor_map=[], json=args.json,
    )
    return cmd_ip_discover(ns)


def cmd_points(args) -> int:
    ns = argparse.Namespace(
        target_ip=args.target_ip, device_instance=args.device_instance,
        port=args.port, dnet=args.dnet, dadr=args.dadr, timeout=args.timeout,
        csv=args.csv, json=args.json,
    )
    return cmd_ip_walk(ns)


def cmd_get(args) -> int:
    ns = argparse.Namespace(
        target_ip=args.target_ip, obj_type=args.obj_type, instance=args.instance,
        prop_id=args.prop_id, port=args.port, dnet=args.dnet, dadr=args.dadr,
        timeout=args.timeout, json=args.json,
    )
    return cmd_ip_read(ns)


def cmd_set(args) -> int:
    ns = argparse.Namespace(
        target_ip=args.target_ip, obj_type=args.obj_type, instance=args.instance,
        value=args.value, prop=args.prop, type=args.type, priority=args.priority,
        port=args.port, dnet=args.dnet, dadr=args.dadr, timeout=args.timeout,
    )
    minutes = hold_minutes(args.minutes)
    if minutes is None:
        return cmd_ip_write(ns)
    if args.prop != PROP_PRESENT_VALUE:
        raise ValueError("--minutes only works on the present value")
    try:
        code = cmd_ip_write(ns)
    except TimeoutError as exc:  # it may still have worked, so it has to be released as well
        print(f"{exc}; releasing it in case it took effect", file=sys.stderr)
        code = 1
    else:
        if code:
            return code
        print(f"Holding for {minutes:g} min. Keep this window open, or press Ctrl+C to release it now")
        try:
            time.sleep(minutes * 60)
        except KeyboardInterrupt:
            print()
    for attempt in range(3):
        try:
            if cmd_release(args) == 0:
                return code
        except OSError as exc:
            print(f"not released yet: {exc}", file=sys.stderr)
        if attempt < 2:
            time.sleep(2)
    print(f"STILL OVERRIDDEN at priority {args.priority}. Release it with the release command", file=sys.stderr)
    return 1


def cmd_release(args) -> int:
    from .bip.client import write_property

    res = write_property(
        args.target_ip, _parse_obj_type(args.obj_type), args.instance, 0,
        prop_id=PROP_PRESENT_VALUE, value_type="null", priority=args.priority,
        target_port=args.port, timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    if res.get("ok"):
        print(f"Released priority {args.priority} to Auto")
        return 0
    print(f"{res.get('pdu')}: {res.get('error')}", file=sys.stderr)
    return 1


def cmd_snapshot(args) -> int:
    from .bip.client import snapshot_controller

    snap = snapshot_controller(
        args.target_ip,
        device_instance=args.device_instance,
        target_port=args.port,
        bind_ip=args.bind,
        timeout=args.timeout,
        dnet=args.dnet,
        dadr=_parse_dadr(args.dadr),
    )
    Path(args.out).write_text(json.dumps(snap, indent=2), encoding="utf-8")
    print(f"wrote snapshot ({len(snap.get('points', []))} points) to {args.out}")
    _print_warnings(snap["warnings"])
    return 0


def cmd_snapshot_diff(args) -> int:
    from .snapshot import diff_snapshots, render_diff_text, snapshot_warnings

    before = json.loads(Path(args.before).read_text(encoding="utf-8"))
    after = json.loads(Path(args.after).read_text(encoding="utf-8"))
    changes = diff_snapshots(before, after)
    if args.json:
        print(json.dumps(changes, indent=2))
    else:
        sys.stdout.write(render_diff_text(changes))
    _print_warnings(snapshot_warnings(before, after))
    return 0


# --- MS/TP subcommands ------------------------------------------------------

def cmd_mstp_capture(args) -> int:
    from .mstp.capture import capture_serial

    info = capture_serial(args.port, args.baud, args.out, args.duration,
                          progress=lambda n: print(f"\r{n} frames", end="", file=sys.stderr))
    print(json.dumps(info, indent=1))
    return 0


def _make_mstp_session(args):
    from .mstp.live import LiveSession, open_serial, replay_source, serial_source

    vendors = parse_vendor_map(args.vendor_map)
    if bool(args.port) == bool(args.replay):
        raise ValueError("give exactly one source: --port COMx (live) or --replay FILE (pcap)")
    if args.port:
        ser = open_serial(args.port, args.baud)
        return (LiveSession(f"{args.port}", args.baud, vendors, record_all=bool(args.record)),
                serial_source(ser))
    return (LiveSession(f"replay {Path(args.replay).name}", args.baud, vendors, record_all=bool(args.record)),
            replay_source(args.replay, args.speed, args.loop))


def _finish(session, args) -> None:
    session.stop()
    if args.record:
        Path(args.record).write_bytes(session.export_pcap())
        print(f"saved {len(session._raw)} records to {args.record}", file=sys.stderr)
    snap = session.snapshot()
    if snap["error"]:
        print(f"source error: {snap['error']}", file=sys.stderr)


def cmd_mstp_monitor(args) -> int:
    from .mstp.monitor import QUIET_TYPES

    session, target = _make_mstp_session(args)
    q: queue.SimpleQueue = queue.SimpleQueue()
    session.subscribe(q.put)
    session.start(target)
    deadline = time.monotonic() + args.duration if args.duration else None
    quiet_hidden = 0
    try:
        while deadline is None or time.monotonic() < deadline:
            try:
                e = q.get(timeout=0.2)
            except queue.Empty:
                if session.finished:
                    break
                continue
            if args.mac is not None and args.mac not in (e["src"], e["dst"]):
                continue
            if not args.all and e["type_id"] in QUIET_TYPES and e["ok"]:
                quiet_hidden += 1
                continue
            flag = "" if e["ok"] else " !CRC"
            dst = "bcast" if e["dst"] == 255 else e["dst"]
            print(f"{e['t']:10.4f}  {e['src']:>3} -> {dst!s:<5} {e['type']:<21} {e['info']}{flag}", flush=True)
    except (KeyboardInterrupt, OSError):
        pass
    _finish(session, args)
    snap = session.snapshot()
    print(f"-- {snap['frames']} frames, {quiet_hidden} token/poll frames hidden, "
          f"{snap['crc_errors']} CRC errors, {snap['utilization_pct']}% util", file=sys.stderr)
    return 1 if snap["error"] else 0


def cmd_mstp_serve(args) -> int:
    from .web import make_server

    session, target = _make_mstp_session(args)
    srv = make_server(
        session, args.host, args.http_port, read_only=bool(getattr(args, "read_only", False)), ledger=_saved_ledger()
    )
    url = f"http://{args.host}:{srv.server_address[1]}/"
    session.start(target)
    print(f"MS/TP live monitor on {url}  (Ctrl+C to stop)", file=sys.stderr)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        _finish(session, args)
    return 0


def _load_points_json(path: str):
    from .device import BacnetPoint

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    pts: dict[tuple[int, int], BacnetPoint] = {}
    for item in raw:
        ot = item["obj_type"]
        if isinstance(ot, str):
            ot = OBJECT_TYPE_BY_NAME[ot.strip().lower()]
        pt = BacnetPoint(
            int(ot),
            int(item["instance"]),
            str(item["name"]),
            item["value"],
            units=int(item.get("units", 95)),
            writable=bool(item.get("writable", False)),
            description=str(item.get("description", "")),
        )
        pts[pt.key] = pt
    return pts


def cmd_mstp_device(args) -> int:
    from .device import VirtualDevice
    from .mstp.live import (
        DeviceController,
        LiveSession,
        open_serial,
        serial_device_source,
        virtual_bus_source,
    )
    from .mstp.monitor import QUIET_TYPES
    from .mstp.mstp_node import MstpMasterNode, MstpNodeConfig
    from .web import make_server

    if bool(args.port) == bool(args.sim_peers):
        raise ValueError("give exactly one bus mode: --port COMx (serial) or --sim-peers (virtual bus)")
    vendors = parse_vendor_map(args.vendor_map)
    instance = args.instance if args.instance is not None else 9000 + args.mac
    name = args.name or f"MSTP-Laptop-{args.mac}"
    points = _load_points_json(args.points) if args.points else {}
    dev = VirtualDevice(instance=instance, name=name, vendor_id=args.vendor_id, points=points)
    cfg = MstpNodeConfig(
        ts=args.mac,
        max_master=args.max_master,
        auto_claim_token=not args.no_auto_claim,
        reply_mode=args.reply_mode,
    )
    ctrl = DeviceController(MstpMasterNode(cfg, dev))
    if args.port:
        ser = open_serial(args.port, args.baud)
        src_desc = f"device@{args.port} (MAC {args.mac})"
        target = serial_device_source(ser, ctrl, echo=args.echo)
    else:
        src_desc = f"virtual-bus (MAC {args.mac})"
        target = virtual_bus_source(ctrl)

    session = LiveSession(src_desc, args.baud, vendors, record_all=bool(args.record), device=ctrl)

    if args.headless:
        q: queue.SimpleQueue = queue.SimpleQueue()
        session.subscribe(q.put)
        session.start(target)
        deadline = time.monotonic() + args.duration if args.duration else None
        try:
            while deadline is None or time.monotonic() < deadline:
                try:
                    e = q.get(timeout=0.2)
                except queue.Empty:
                    if session.finished:
                        break
                    continue
                if e["type_id"] in QUIET_TYPES and e["ok"]:
                    continue
                flag = "" if e["ok"] else " !CRC"
                dst = "bcast" if e["dst"] == 255 else e["dst"]
                print(f"{e['t']:10.4f}  {e['src']:>3} -> {dst!s:<5} {e['type']:<21} {e['info']}{flag}", flush=True)
        except (KeyboardInterrupt, OSError):
            pass
        _finish(session, args)
        return 1 if session.snapshot()["error"] else 0

    srv = make_server(session, args.host, args.http_port, ledger=_saved_ledger())
    url = f"http://{args.host}:{srv.server_address[1]}/"
    session.start(target)
    print(f"MS/TP device (MAC {args.mac}, Device,{instance}) + monitor on {url}  (Ctrl+C to stop)", file=sys.stderr)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        _finish(session, args)
    return 0


# --- BACnet/IP subcommands --------------------------------------------------

def cmd_ip_discover(args) -> int:
    from .bip.client import discover
    from .bip.foreign import parse_bbmd

    bbmd = parse_bbmd(args.bbmd)
    devs = discover(
        bind_ip=args.bind,
        port=args.port,
        broadcast_ip=args.broadcast,
        target_port=args.target_port,
        low=args.low,
        high=args.high,
        timeout=args.timeout,
        bbmd=bbmd,
        vendor_names=parse_vendor_map(args.vendor_map),
    )
    if args.json:
        print(json.dumps(devs, indent=2))
    else:
        for d in devs:
            route = f" (net={d['snet']} adr={d['sadr']})" if d["snet"] is not None else ""
            print(f"Device,{d['instance']:<7} {d['ip']}:{d['port']}  {d['vendor']} ({d['vendor_id']}){route}")
        print(f"-- {len(devs)} device(s) found", file=sys.stderr)
    return 0


def cmd_ip_read(args) -> int:
    from .bip.client import read_property

    res = read_property(
        args.target_ip,
        _parse_obj_type(args.obj_type),
        args.instance,
        args.prop_id,
        target_port=args.port,
        timeout=args.timeout,
        dnet=args.dnet,
        dadr=_parse_dadr(args.dadr),
    )
    if args.json:
        print(json.dumps(res, indent=2))
    elif res.get("ok"):
        print(res.get("value"))
    else:
        print(f"{res.get('pdu')}: {res.get('error')}", file=sys.stderr)
        return 1
    return 0


def cmd_ip_write(args) -> int:
    from .bip.client import write_property

    raw = args.value
    try:
        val: float | int | bool | str = int(raw) if raw.isdigit() else float(raw)
    except ValueError:
        val = raw
    res = write_property(
        args.target_ip,
        _parse_obj_type(args.obj_type),
        args.instance,
        val,
        prop_id=args.prop,
        value_type=args.type,
        priority=args.priority,
        target_port=args.port,
        timeout=args.timeout,
        dnet=args.dnet,
        dadr=_parse_dadr(args.dadr),
    )
    if res.get("ok"):
        print("WriteProperty SimpleAck")
        return 0
    print(f"{res.get('pdu')}: {res.get('error')}", file=sys.stderr)
    return 1


def cmd_ip_walk(args) -> int:
    from .bip.client import walk_device
    from .bip.report import device_objects_csv

    info = walk_device(
        args.target_ip,
        device_instance=args.device_instance,
        target_port=args.port,
        timeout=args.timeout,
        dnet=args.dnet,
        dadr=_parse_dadr(args.dadr),
    )
    if args.csv:
        Path(args.csv).write_text(device_objects_csv(info), encoding="utf-8")
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print(f"Device,{info['instance']} ({info['name']}) @ {info['ip']}:{info['port']} "
              f"[{info['vendor_name']} / {info['model_name']}]")
        for obj in info["objects"]:
            print(f"  {obj['type_name']},{obj['instance']:<5}  {obj['name'] or '-':<24} = {obj['present_value']}")
    _print_warnings(info["warnings"])
    return 0


def cmd_ip_routers(args) -> int:
    from .bip.client import discover_routers

    routers = discover_routers(broadcast_ip=args.broadcast, target_port=args.port, timeout=args.timeout)
    if args.json:
        print(json.dumps(routers, indent=2))
    elif not routers:
        print("No BACnet routers responded.")
    else:
        for r in routers:
            nets = ", ".join(str(n) for n in r["networks"])
            print(f"{r['ip']}:{r['port']}  networks=[{nets}]")
    return 0


def cmd_ip_inspect(args) -> int:
    from .bip.client import inspect_object

    info = inspect_object(
        args.target_ip, _parse_obj_type(args.obj_type), args.instance,
        target_port=args.port, timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        unit = f" {info['unit_name']}" if info.get("unit_name") else ""
        print(f"{info['type_name']},{info['instance']} ({info.get('name') or '-'}) = {info.get('present_value')}{unit}")
        if info.get("status_flags"):
            flags = [k for k, v in info["status_flags"].items() if v]
            print(f"  Status flags: {', '.join(flags) if flags else 'normal'}")
        for p in info["properties"]:
            print(f"  [{p['id']:>3}] {p['name']:<24} {p['value']}")
    return 0


def cmd_ip_cov(args) -> int:
    if getattr(args, "listen", False):
        from .bip.client import stream_cov

        def _print_ev(ev: dict) -> None:
            print(json.dumps(ev), flush=True)

        stream_cov(
            args.target_ip, _parse_obj_type(args.obj_type), args.instance,
            duration_s=args.duration, confirmed=args.confirmed, lifetime_s=args.lifetime,
            target_port=args.port, timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
            on_event=_print_ev,
        )
        return 0
    from .bip.client import subscribe_cov

    res = subscribe_cov(
        args.target_ip, _parse_obj_type(args.obj_type), args.instance,
        confirmed=args.confirmed, lifetime_s=args.lifetime,
        target_port=args.port, timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_bdt(args) -> int:
    from .bip.client import read_bdt

    entries = read_bdt(args.bbmd_ip, target_port=args.port, timeout=args.timeout)
    print(json.dumps(entries, indent=2))
    return 0


def cmd_ip_fdt(args) -> int:
    from .bip.client import read_fdt

    entries = read_fdt(args.bbmd_ip, target_port=args.port, timeout=args.timeout)
    print(json.dumps(entries, indent=2))
    return 0


def _make_bip_session(args):
    from .bip.foreign import parse_bbmd
    from .bip.live import BipLiveSession, bip_replay_source, udp_source

    vendors = parse_vendor_map(args.vendor_map)
    if args.replay:
        return (BipLiveSession(f"replay {Path(args.replay).name}", vendors, record_all=bool(args.record)),
                bip_replay_source(args.replay, args.speed, args.loop))
    return (BipLiveSession(f"udp {args.bind}:{args.port}", vendors, record_all=bool(args.record)),
            udp_source(args.bind, args.port, parse_bbmd(args.bbmd)))


def cmd_ip_monitor(args) -> int:
    session, target = _make_bip_session(args)
    q: queue.SimpleQueue = queue.SimpleQueue()
    session.subscribe(q.put)
    session.start(target)
    deadline = time.monotonic() + args.duration if args.duration else None
    try:
        while deadline is None or time.monotonic() < deadline:
            try:
                e = q.get(timeout=0.2)
            except queue.Empty:
                if session.finished:
                    break
                continue
            if args.ip and args.ip not in (e["src"], e["dst"], e.get("orig") or "") and not (
                e["src"].startswith(args.ip + ":") or e["dst"].startswith(args.ip + ":")
            ):
                continue
            flag = "" if e["ok"] else " !BVLC"
            print(f"{e['t']:10.4f}  {e['src']:<21} -> {e['dst']:<21} {e['type']:<24} {e['info']}{flag}", flush=True)
    except (KeyboardInterrupt, OSError):
        pass
    _finish(session, args)
    snap = session.snapshot()
    print(f"-- {snap['frames']} packets, {snap['crc_errors']} malformed BVLC, {snap['kbps']} kbps", file=sys.stderr)
    return 1 if snap["error"] else 0


def cmd_ip_serve(args) -> int:
    from .web import make_server

    session, target = _make_bip_session(args)
    srv = make_server(
        session, args.host, args.http_port, read_only=bool(getattr(args, "read_only", False)), ledger=_saved_ledger()
    )
    url = f"http://{args.host}:{srv.server_address[1]}/"
    session.start(target)
    print(f"BACnet/IP live monitor on {url}  (Ctrl+C to stop)", file=sys.stderr)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        _finish(session, args)
    return 0


def cmd_ip_device(args) -> int:
    from .bip.live import BipDeviceController, BipLiveSession, udp_device_source, virtual_lan_source
    from .device import VirtualDevice
    from .web import make_server

    vendors = parse_vendor_map(args.vendor_map)
    points = _load_points_json(args.points) if args.points else {}
    dev = VirtualDevice(instance=args.instance, name=args.name, vendor_id=args.vendor_id, points=points)
    ctrl = BipDeviceController(dev, local_ip=args.bind if args.bind != "0.0.0.0" else "127.0.0.1", local_port=args.port)
    if args.sim_peers:
        src_desc = f"virtual-lan (Device,{args.instance})"
        target = virtual_lan_source(ctrl)
    else:
        src_desc = f"udp-device@{args.bind}:{args.port} (Device,{args.instance})"
        target = udp_device_source(args.bind, args.port, ctrl, broadcast_ip=args.broadcast)

    session = BipLiveSession(src_desc, vendors, record_all=bool(args.record), device=ctrl)

    if args.headless:
        q: queue.SimpleQueue = queue.SimpleQueue()
        session.subscribe(q.put)
        session.start(target)
        deadline = time.monotonic() + args.duration if args.duration else None
        try:
            while deadline is None or time.monotonic() < deadline:
                try:
                    e = q.get(timeout=0.2)
                except queue.Empty:
                    if session.finished:
                        break
                    continue
                print(f"{e['t']:10.4f}  {e['src']:<21} -> {e['dst']:<21} {e['type']:<24} {e['info']}", flush=True)
        except (KeyboardInterrupt, OSError):
            pass
        _finish(session, args)
        return 1 if session.snapshot()["error"] else 0

    srv = make_server(session, args.host, args.http_port, ledger=_saved_ledger())
    url = f"http://{args.host}:{srv.server_address[1]}/"
    session.start(target)
    print(f"BACnet/IP device (Device,{args.instance}) + monitor on {url}  (Ctrl+C to stop)", file=sys.stderr)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        _finish(session, args)
    return 0


def cmd_mstp_ports(args) -> int:
    from .mstp.serial_io import list_serial_ports

    ports = list_serial_ports()
    if args.json:
        print(json.dumps(ports, indent=2))
    elif not ports:
        print("No serial/COM ports found.")
    else:
        for p in ports:
            print(f"{p['device']:<10} {p['description']} {p['hwid']}".rstrip())
    return 0


def cmd_mstp_autobaud(args) -> int:
    from .mstp.serial_io import detect_baud

    bauds = tuple(int(b) for b in args.bauds.split(",") if b.strip())
    ranked = detect_baud(args.port, bauds=bauds, sample_s=args.sample_s)
    for row in ranked:
        print(
            f"{row['baud']:>7} baud  valid={row['valid_frames']:<4} "
            f"hdr_err={row['header_crc_errors']:<3} data_err={row['data_crc_errors']:<3} "
            f"noise={row['noise_bytes']:<4} bytes={row['bytes']}"
        )
    best = ranked[0]
    if best["valid_frames"] > 0:
        print(f"-- recommended baud: {best['baud']}")
        return 0
    print("-- no valid MS/TP frames detected at any tested baud", file=sys.stderr)
    return 1


def cmd_ip_rpm(args) -> int:
    from .bip.client import read_property_multiple

    specs: list[tuple[int, int, list[int]]] = []
    for raw in args.specs:
        obj_part, _, props_part = raw.partition(":")
        ot_s, _, inst_s = obj_part.partition(",")
        if not inst_s or not props_part:
            raise ValueError(f"bad spec '{raw}', expected TYPE,INST:PROP1,PROP2")
        props = [int(x) for x in props_part.split(",") if x.strip()]
        specs.append((_parse_obj_type(ot_s), int(inst_s), props))
    res = read_property_multiple(
        args.target_ip, specs, target_port=args.port, timeout=args.timeout,
        dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_whohas(args) -> int:
    from .bip.client import who_has

    ot = _parse_obj_type(args.obj[0]) if args.obj else None
    inst = int(args.obj[1]) if args.obj else None
    found = who_has(
        obj_type=ot, instance=inst, obj_name=args.name,
        broadcast_ip=args.broadcast, target_port=args.port, timeout=args.timeout,
    )
    print(json.dumps(found, indent=2))
    return 0


def cmd_ip_timesync(args) -> int:
    from .bip.client import time_sync

    res = time_sync(target_ip=args.target, target_port=args.port, utc=args.utc)
    print(json.dumps(res, indent=2))
    return 0


def cmd_ip_poll(args) -> int:
    from .bip.client import poll_point

    res = poll_point(
        args.target_ip, _parse_obj_type(args.obj_type), args.instance, args.prop_id,
        count=args.count, interval_s=args.interval, target_port=args.port,
        timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0


def cmd_siemens_p1_capture(args) -> int:
    from .siemens.adapters import capture_p1_serial
    from .siemens.p1 import analyze_p1_bursts, render_p1_text

    bursts = capture_p1_serial(
        args.port, baud=args.baud, duration_s=args.duration, gap_ms=args.gap_ms, out_jsonl=args.out
    )
    res = analyze_p1_bursts(bursts, baud=args.baud, label=args.port)
    sys.stdout.write(render_p1_text(res))
    if args.out:
        print(f"saved {len(bursts)} bursts to {args.out}", file=sys.stderr)
    return 0


def cmd_siemens_p1_analyze(args) -> int:
    from .siemens.adapters import load_p1_jsonl
    from .siemens.p1 import analyze_p1_bursts, render_p1_text

    bursts = load_p1_jsonl(args.trace)
    res = analyze_p1_bursts(bursts, baud=args.baud, label=Path(args.trace).name)
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1), encoding="utf-8")
    sys.stdout.write(render_p1_text(res))
    return 0


def cmd_siemens_p2_analyze(args) -> int:
    from .siemens.adapters import read_p2_pcap
    from .siemens.p2 import analyze_p2_packets, render_p2_text

    pkts = read_p2_pcap(args.capture)
    res = analyze_p2_packets(pkts, label=Path(args.capture).name)
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1), encoding="utf-8")
    sys.stdout.write(render_p2_text(res))
    return 0


def cmd_siemens_p2_scan(args) -> int:
    from .siemens.adapters import scan_p2_hosts

    ports = tuple(int(p) for p in args.ports.split(",") if p.strip())
    found = scan_p2_hosts(args.targets, ports=ports, timeout=args.timeout)
    if args.json:
        print(json.dumps(found, indent=2))
    elif not found:
        print("No open Siemens P2 TCP ports found.")
    else:
        for host in found:
            plist = ", ".join(f"{p['port']} ({p['service']})" for p in host["open_ports"])
            print(f"{host['ip']:<16} {plist}")
    return 0


# --- New commissioning / protocol / MS/TP parity commands -------------------

def cmd_ip_wpm(args) -> int:
    from .bip.client import write_property_multiple

    writes = []
    for spec in args.specs:
        # TYPE,INST=VALUE[:PRIORITY]
        lhs, sep, rhs = spec.partition("=")
        if not sep or "," not in lhs:
            raise ValueError(f"bad spec '{spec}', expected TYPE,INST=VALUE[:PRIORITY]")
        ot_s, inst_s = lhs.split(",", 1)
        val_s, _, prio_s = rhs.partition(":")
        prio = int(prio_s) if prio_s else args.priority
        vtype = "null" if val_s.lower() == "null" else None
        val = 0 if vtype == "null" else float(val_s) if val_s.replace(".", "", 1).replace("-", "", 1).isdigit() else val_s
        writes.append((_parse_obj_type(ot_s), int(inst_s), args.prop, val, vtype, prio))
    res = write_property_multiple(
        args.target_ip, writes, target_port=args.port, timeout=args.timeout,
        dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_trend(args) -> int:
    from .bip.client import read_range

    res = read_range(
        args.target_ip, _parse_obj_type(args.obj_type), args.instance, args.prop_id,
        start=args.start, count=args.count, target_port=args.port, timeout=args.timeout,
        dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_alarms(args) -> int:
    from .bip.client import get_alarms

    res = get_alarms(
        args.target_ip, use_summary=args.summary, target_port=args.port, timeout=args.timeout,
        dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_ack_alarm(args) -> int:
    from .bip.client import acknowledge_alarm

    res = acknowledge_alarm(
        args.target_ip, _parse_obj_type(args.obj_type), args.instance, args.event_state, args.source,
        target_port=args.port, timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_reinit(args) -> int:
    from .bip.client import reinitialize_device

    if not args.yes:
        raise ValueError("ReinitializeDevice modifies live controllers; re-run with --yes to confirm")
    state_map = {"coldstart": 0, "warmstart": 1, "startbackup": 2, "endbackup": 3, "startrestore": 4, "endrestore": 5, "abortrestore": 6}
    state = state_map[args.state] if args.state in state_map else int(args.state)
    res = reinitialize_device(
        args.target_ip, state, password=args.password, target_port=args.port, timeout=args.timeout,
        dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_dcc(args) -> int:
    from .bip.client import device_communication_control

    if not args.yes:
        raise ValueError("DeviceCommunicationControl modifies live controllers; re-run with --yes to confirm")
    mode_map = {"enable": 0, "disable": 1, "disable-initiation": 2}
    mode = mode_map[args.mode] if args.mode in mode_map else int(args.mode)
    res = device_communication_control(
        args.target_ip, mode, time_duration=args.duration, password=args.password,
        target_port=args.port, timeout=args.timeout, dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_write_bdt(args) -> int:
    from .bip.client import write_bdt

    if not args.yes:
        raise ValueError("Write-BDT modifies live BBMD routing; re-run with --yes to confirm")
    entries = json.loads(Path(args.file).read_text(encoding="utf-8"))
    res = write_bdt(args.bbmd_ip, entries, target_port=args.port, timeout=args.timeout)
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_delete_fdt(args) -> int:
    from .bip.client import delete_fdt_entry

    if not args.yes:
        raise ValueError("Delete-FDT-Entry modifies live BBMD state; re-run with --yes to confirm")
    res = delete_fdt_entry(args.bbmd_ip, args.entry_ip, args.entry_port, target_port=args.port, timeout=args.timeout)
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ip_log(args) -> int:
    from .bip.client import poll_log

    pts = []
    for raw in args.points:
        parts = raw.split(",")
        if len(parts) < 2:
            raise ValueError(f"bad point '{raw}', expected TYPE,INST[,PROP]")
        ot = _parse_obj_type(parts[0])
        inst = int(parts[1])
        pid = int(parts[2]) if len(parts) >= 3 else PROP_PRESENT_VALUE
        pts.append((ot, inst, pid))
    rows = poll_log(
        args.target_ip, pts, args.out, interval_s=args.interval, count=args.count,
        fmt=args.format, max_rows=args.max_rows, target_port=args.port, timeout=args.timeout,
        dnet=args.dnet, dadr=_parse_dadr(args.dadr),
    )
    print(f"logged {rows} rows to {args.out}")
    return 0


def cmd_ip_topology(args) -> int:
    from .bip.client import discover, discover_routers, read_bdt
    from .topology import build_topology, render_topology_mermaid, render_topology_svg

    routers = discover_routers(broadcast_ip=args.broadcast, target_port=args.port, timeout=args.timeout)
    devices = discover(broadcast_ip=args.broadcast, target_port=args.port, timeout=args.timeout)
    bdt_map: dict[str, list[dict]] = {}
    for bip in args.bbmd:
        try:
            bdt_map[bip] = read_bdt(bip, target_port=args.port, timeout=args.timeout)
        except OSError:
            pass
    topo = build_topology(routers=routers, devices=devices, bdt_map=bdt_map)
    if args.mermaid:
        sys.stdout.write(render_topology_mermaid(topo))
    elif args.svg:
        Path(args.svg).write_text(render_topology_svg(topo), encoding="utf-8")
        print(f"wrote SVG topology to {args.svg}")
    else:
        print(json.dumps(topo, indent=2))
    return 0


def _with_mstp_controller(args, fn):
    from .device import VirtualDevice
    from .mstp.live import DeviceController, LiveSession, open_serial, serial_source, virtual_bus_source
    from .mstp.mstp_node import MstpMasterNode, MstpNodeConfig

    dev = VirtualDevice(instance=args.instance, name=f"CLI-MSTP-{args.mac}")
    ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=args.mac), dev))
    sess = LiveSession("cli-mstp", args.baud, dict(bacnet.VENDOR_NAMES), device=ctrl)
    if args.sim_peers:
        target = virtual_bus_source(ctrl, tick_s=0.001)
    elif args.port:
        target = serial_source(open_serial(args.port, args.baud))
    else:
        raise ValueError("specify --port COMx or --sim-peers")
    sess.start(target)
    try:
        return fn(ctrl)
    finally:
        sess.stop()


def cmd_mstp_scan(args) -> int:
    def run(ctrl):
        devs = ctrl.discover_devices(timeout=args.timeout)
        if args.json:
            print(json.dumps(devs, indent=2))
        else:
            for d in devs:
                print(f"MAC {d['mac']:>3}  Device,{d['instance']}  {d.get('vendor', '')}")
        return 0
    return _with_mstp_controller(args, run)


def cmd_mstp_points(args) -> int:
    def run(ctrl):
        info = ctrl.walk_peer(args.mac_target, device_instance=args.device_instance, timeout=args.timeout)
        print(json.dumps(info, indent=2))
        _print_warnings(info["warnings"])
        return 0
    return _with_mstp_controller(args, run)


def cmd_mstp_get(args) -> int:
    def run(ctrl):
        res = ctrl.inspect_peer_object(args.mac_target, _parse_obj_type(args.obj_type), args.instance_id, timeout=args.timeout)
        print(json.dumps(res, indent=2))
        return 0
    return _with_mstp_controller(args, run)


def cmd_mstp_set(args) -> int:
    def run(ctrl):
        res = ctrl.write_peer_property(
            args.mac_target, _parse_obj_type(args.obj_type), args.instance_id, args.prop, args.value,
            priority=args.priority, timeout=args.timeout,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return _with_mstp_controller(args, run)


def cmd_mstp_release(args) -> int:
    def run(ctrl):
        res = ctrl.write_peer_property(
            args.mac_target, _parse_obj_type(args.obj_type), args.instance_id, PROP_PRESENT_VALUE, 0,
            value_type="null", priority=args.priority, timeout=args.timeout,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return _with_mstp_controller(args, run)


def cmd_profile(args) -> int:
    from .profiles import delete_profile, list_profiles, load_profile, save_profile

    if args.profile_cmd == "list":
        for p in list_profiles():
            print(f"{p['name']}  ({p['path']})")
    elif args.profile_cmd == "show":
        print(json.dumps(load_profile(args.name), indent=2))
    elif args.profile_cmd == "save":
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        out = save_profile(args.name, data)
        print(f"saved profile '{args.name}' -> {out}")
    elif args.profile_cmd == "delete":
        print("deleted" if delete_profile(args.name) else "not found")
    return 0


def cmd_checklist(args) -> int:
    from .checklist import render_checklist_csv, render_checklist_html, sample_checklist
    from .checklist_runner import run_checklist

    if args.checklist_cmd == "sample":
        data = sample_checklist()
        if args.out:
            Path(args.out).write_text(json.dumps(data, indent=2), encoding="utf-8")
            print(f"wrote sample checklist to {args.out}")
        else:
            print(json.dumps(data, indent=2))
        return 0
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    report = run_checklist(plan)
    if args.html:
        Path(args.html).write_text(render_checklist_html(report), encoding="utf-8")
    if args.csv:
        Path(args.csv).write_text(render_checklist_csv(report), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def cmd_shell(args) -> int:
    from .shell import run_shell

    return run_shell(read_only=bool(args.read_only))


# --- Parser -----------------------------------------------------------------

def _add_mstp_source_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--port", help="serial port of the RS-485 adapter, e.g. COM3 (live)")
    p.add_argument("--baud", type=int, default=38400)
    p.add_argument("--replay", metavar="PCAP", help="replay a capture instead of reading hardware")
    p.add_argument("--speed", type=float, default=1.0, help="replay speed multiplier; 0 = as fast as possible")
    p.add_argument("--loop", action="store_true", help="repeat the replay forever")
    p.add_argument("--vendor-map", action="append", default=[], metavar="ID=Name")
    p.add_argument("--record", metavar="PCAP", help="also save every frame to this pcap on exit")


def _add_bip_source_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--bind", default="0.0.0.0", help="local bind IP (default 0.0.0.0)")
    p.add_argument("--port", type=int, default=DEFAULT_BIP_PORT, help="UDP port (default 47808)")
    p.add_argument("--bbmd", metavar="IP:PORT", help="stay registered with this BBMD to see its broadcasts")
    p.add_argument("--replay", metavar="PCAP", help="replay a BACnet/IP capture instead of live UDP")
    p.add_argument("--speed", type=float, default=1.0, help="replay speed multiplier; 0 = as fast as possible")
    p.add_argument("--loop", action="store_true", help="repeat the replay forever")
    p.add_argument("--vendor-map", action="append", default=[], metavar="ID=Name")
    p.add_argument("--record", metavar="PCAP", help="also save every packet to this pcap on exit")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bacnet_tools", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    # Field-tech quick shortcuts
    sc = sub.add_parser("scan", help="discover BACnet/IP controllers on the network (Who-Is)")
    sc.add_argument("--broadcast", default="255.255.255.255")
    sc.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    sc.add_argument("--bbmd", metavar="IP:PORT")
    sc.add_argument("--timeout", type=float, default=2.0)
    sc.add_argument("--json", action="store_true")
    sc.set_defaults(fn=cmd_scan)

    pts = sub.add_parser("points", help="list all objects/points on a controller")
    pts.add_argument("target_ip")
    pts.add_argument("--device-instance", type=int)
    pts.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    pts.add_argument("--dnet", type=int)
    pts.add_argument("--dadr")
    pts.add_argument("--timeout", type=float, default=3.0)
    pts.add_argument("--csv", metavar="PATH")
    pts.add_argument("--json", action="store_true")
    pts.set_defaults(fn=cmd_points)

    gt = sub.add_parser("get", help="read a point value from a controller")
    gt.add_argument("target_ip")
    gt.add_argument("obj_type")
    gt.add_argument("instance", type=int)
    gt.add_argument("prop_id", nargs="?", type=int, default=PROP_PRESENT_VALUE)
    gt.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    gt.add_argument("--dnet", type=int)
    gt.add_argument("--dadr")
    gt.add_argument("--timeout", type=float, default=3.0)
    gt.add_argument("--json", action="store_true")
    gt.set_defaults(fn=cmd_get)

    st = sub.add_parser("set", help="override a point value (default priority 8)")
    st.add_argument("target_ip")
    st.add_argument("obj_type")
    st.add_argument("instance", type=int)
    st.add_argument("value")
    st.add_argument("--priority", type=int, default=8)
    st.add_argument("--minutes", help="hold it for this long (1 to 480), then release it")
    st.add_argument("--prop", type=int, default=PROP_PRESENT_VALUE)
    st.add_argument("--type", choices=("real", "unsigned", "bool", "enum", "string", "null"))
    st.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    st.add_argument("--dnet", type=int)
    st.add_argument("--dadr")
    st.add_argument("--timeout", type=float, default=3.0)
    st.set_defaults(fn=cmd_set)

    rl = sub.add_parser("release", help="release a priority override back to Auto (NULL)")
    rl.add_argument("target_ip")
    rl.add_argument("obj_type")
    rl.add_argument("instance", type=int)
    rl.add_argument("--priority", type=int, default=8)
    rl.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    rl.add_argument("--dnet", type=int)
    rl.add_argument("--dadr")
    rl.add_argument("--timeout", type=float, default=3.0)
    rl.set_defaults(fn=cmd_release)

    sn = sub.add_parser("snapshot", help="save a controller setpoint/state snapshot to JSON")
    sn.add_argument("target_ip")
    sn.add_argument("--out", required=True, metavar="PATH")
    sn.add_argument("--device-instance", type=int)
    sn.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    sn.add_argument("--bind", default="0.0.0.0")
    sn.add_argument("--dnet", type=int)
    sn.add_argument("--dadr")
    sn.add_argument("--timeout", type=float, default=3.0)
    sn.set_defaults(fn=cmd_snapshot)

    sd = sub.add_parser("snapshot-diff", help="compare two saved controller snapshots")
    sd.add_argument("before")
    sd.add_argument("after")
    sd.add_argument("--json", action="store_true")
    sd.set_defaults(fn=cmd_snapshot_diff)

    # Top-level unified commands
    a = sub.add_parser("analyze", help="analyse a BACnet MS/TP or BACnet/IP pcap/pcapng capture")
    a.add_argument("capture")
    a.add_argument("--label")
    a.add_argument("--json", metavar="PATH", help="also write full results as JSON")
    a.add_argument("--timeline-csv", metavar="PATH")
    a.add_argument("--strict", action="store_true", help="exit 1 when a critical finding exists")
    _add_analysis_args(a)
    a.set_defaults(fn=cmd_analyze)

    c = sub.add_parser("compare", help="compare two captures (or saved .json results)")
    c.add_argument("a")
    c.add_argument("b")
    _add_analysis_args(c)
    c.set_defaults(fn=cmd_compare)

    all_scenarios = sorted(set(MSTP_SCENARIOS) | set(BIP_SCENARIOS))
    s = sub.add_parser("simulate", help="generate a synthetic MS/TP or BACnet/IP capture")
    s.add_argument("--scenario", choices=all_scenarios, required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--duration", type=float, default=120.0)
    s.set_defaults(fn=cmd_simulate)

    x = sub.add_parser("csv", help="dump every MS/TP frame or BACnet/IP packet as CSV")
    x.add_argument("capture")
    x.add_argument("--out", required=True)
    x.add_argument("--proto", choices=("auto", "mstp", "ip"), default="auto")
    x.set_defaults(fn=cmd_csv)

    doc = sub.add_parser("doctor", help="check serial ports, UDP 47808, and non-admin environment")
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(fn=cmd_doctor)

    rep = sub.add_parser("report", help="generate a standalone offline HTML diagnostic report")
    rep.add_argument("capture")
    rep.add_argument("--out", required=True)
    rep.add_argument("--label")
    _add_analysis_args(rep)
    rep.set_defaults(fn=cmd_report)

    ui = sub.add_parser("ui", help="launch the BACnetTools Engineering Workbench web UI")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--http-port", type=int, default=8765)
    ui.add_argument("--open", action="store_true")
    ui.add_argument("--read-only", action="store_true", help="enforce server-side Read-Only Safe Mode (blocks writes)")
    ui.set_defaults(fn=cmd_ui)

    # MS/TP subcommands
    mstp_p = sub.add_parser("mstp", help="BACnet MS/TP live capture, monitor, web UI, and virtual device")
    mstp_sub = mstp_p.add_subparsers(dest="mstp_command", required=True)

    cap = mstp_sub.add_parser("capture", help="capture from an RS-485 serial adapter to pcap (needs pyserial)")
    cap.add_argument("--port", required=True, help="e.g. COM5")
    cap.add_argument("--baud", type=int, default=38400)
    cap.add_argument("--out", required=True)
    cap.add_argument("--duration", type=float, help="seconds; default until Ctrl+C")
    cap.set_defaults(fn=cmd_mstp_capture)

    m = mstp_sub.add_parser("monitor", help="live decoded MS/TP frame stream in the terminal")
    _add_mstp_source_args(m)
    m.add_argument("--all", action="store_true", help="also show tokens and poll-for-master")
    m.add_argument("--mac", type=int, help="only frames from or to this MAC")
    m.add_argument("--duration", type=float, help="seconds; default until Ctrl+C")
    m.set_defaults(fn=cmd_mstp_monitor)

    w = mstp_sub.add_parser("serve", help="live MS/TP web UI (decoded frames, node table, pcap download)")
    _add_mstp_source_args(w)
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--http-port", type=int, default=8765)
    w.add_argument("--open", action="store_true")
    w.add_argument("--read-only", action="store_true", help="enforce server-side Read-Only Safe Mode")
    w.set_defaults(fn=cmd_mstp_serve)

    d = mstp_sub.add_parser("device", help="act as an active MS/TP device with dummy points + live monitor")
    d.add_argument("--port", help="serial port of the RS-485 adapter, e.g. COM3")
    d.add_argument("--sim-peers", action="store_true", help="run on an in-memory bus with virtual peer devices")
    d.add_argument("--baud", type=int, default=38400)
    d.add_argument("--mac", type=int, default=120, help="this device's MS/TP MAC address (0-127, default 120)")
    d.add_argument("--max-master", type=int, default=127)
    d.add_argument("--instance", type=int)
    d.add_argument("--name")
    d.add_argument("--vendor-id", type=int, default=0)
    d.add_argument("--points", metavar="JSON")
    d.add_argument("--reply-mode", choices=("immediate", "postponed"), default="immediate")
    d.add_argument("--no-auto-claim", action="store_true")
    d.add_argument("--echo", action="store_true")
    d.add_argument("--vendor-map", action="append", default=[], metavar="ID=Name")
    d.add_argument("--record", metavar="PCAP")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--http-port", type=int, default=8765)
    d.add_argument("--open", action="store_true")
    d.add_argument("--headless", action="store_true")
    d.add_argument("--duration", type=float)
    d.set_defaults(fn=cmd_mstp_device)

    mp = mstp_sub.add_parser("ports", help="list available serial/COM ports")
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(fn=cmd_mstp_ports)

    ab = mstp_sub.add_parser("autobaud", help="auto-detect MS/TP trunk baud rate on a COM port")
    ab.add_argument("--port", required=True)
    ab.add_argument("--bauds", default="9600,19200,38400,76800,115200")
    ab.add_argument("--sample-s", type=float, default=1.2)
    ab.set_defaults(fn=cmd_mstp_autobaud)

    def _add_mstp_cli_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--port", help="RS-485 serial port (e.g. COM3)")
        sp.add_argument("--sim-peers", action="store_true", help="use simulated virtual MS/TP bus")
        sp.add_argument("--baud", type=int, default=38400)
        sp.add_argument("--mac", type=int, default=120)
        sp.add_argument("--instance", type=int, default=9099)
        sp.add_argument("--timeout", type=float, default=3.0)

    msc = mstp_sub.add_parser("scan", help="discover MS/TP devices via Who-Is")
    _add_mstp_cli_args(msc)
    msc.add_argument("--json", action="store_true")
    msc.set_defaults(fn=cmd_mstp_scan)

    mpt = mstp_sub.add_parser("points", help="walk object-list on an MS/TP device")
    mpt.add_argument("mac_target", type=int)
    mpt.add_argument("--device-instance", type=int)
    _add_mstp_cli_args(mpt)
    mpt.set_defaults(fn=cmd_mstp_points)

    mgt = mstp_sub.add_parser("get", help="inspect an object on an MS/TP device")
    mgt.add_argument("mac_target", type=int)
    mgt.add_argument("obj_type")
    mgt.add_argument("instance_id", type=int)
    _add_mstp_cli_args(mgt)
    mgt.set_defaults(fn=cmd_mstp_get)

    mst = mstp_sub.add_parser("set", help="override a point on an MS/TP device")
    mst.add_argument("mac_target", type=int)
    mst.add_argument("obj_type")
    mst.add_argument("instance_id", type=int)
    mst.add_argument("value")
    mst.add_argument("--prop", type=int, default=PROP_PRESENT_VALUE)
    mst.add_argument("--priority", type=int, default=8)
    _add_mstp_cli_args(mst)
    mst.set_defaults(fn=cmd_mstp_set)

    mrl = mstp_sub.add_parser("release", help="release a priority override on an MS/TP device")
    mrl.add_argument("mac_target", type=int)
    mrl.add_argument("obj_type")
    mrl.add_argument("instance_id", type=int)
    mrl.add_argument("--priority", type=int, default=8)
    _add_mstp_cli_args(mrl)
    mrl.set_defaults(fn=cmd_mstp_release)

    # BACnet/IP subcommands
    ip_p = sub.add_parser("ip", help="BACnet/IP (Annex J) discovery, read/write, walk, BBMD, monitor, and device")
    ip_sub = ip_p.add_subparsers(dest="ip_command", required=True)

    disc = ip_sub.add_parser("discover", help="send Who-Is and list responding BACnet/IP devices")
    disc.add_argument("--bind", default="0.0.0.0")
    disc.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    disc.add_argument("--broadcast", default="255.255.255.255")
    disc.add_argument("--target-port", type=int, default=DEFAULT_BIP_PORT)
    disc.add_argument("--bbmd", metavar="IP:PORT", help="register as Foreign Device with BBMD and distribute broadcast")
    disc.add_argument("--low", type=int)
    disc.add_argument("--high", type=int)
    disc.add_argument("--timeout", type=float, default=3.0)
    disc.add_argument("--vendor-map", action="append", default=[], metavar="ID=Name")
    disc.add_argument("--json", action="store_true")
    disc.set_defaults(fn=cmd_ip_discover)

    rd = ip_sub.add_parser("read", help="read a BACnet property from a BACnet/IP device (or routed MS/TP)")
    rd.add_argument("target_ip")
    rd.add_argument("obj_type")
    rd.add_argument("instance", type=int)
    rd.add_argument("prop_id", nargs="?", type=int, default=PROP_PRESENT_VALUE)
    rd.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    rd.add_argument("--dnet", type=int, help="destination network number for routed requests")
    rd.add_argument("--dadr", help="destination MAC/address (decimal or hex, e.g. 12 or 0c)")
    rd.add_argument("--timeout", type=float, default=3.0)
    rd.add_argument("--json", action="store_true")
    rd.set_defaults(fn=cmd_ip_read)

    wr = ip_sub.add_parser("write", help="write a BACnet property on a BACnet/IP device")
    wr.add_argument("target_ip")
    wr.add_argument("obj_type")
    wr.add_argument("instance", type=int)
    wr.add_argument("value")
    wr.add_argument("--prop", type=int, default=PROP_PRESENT_VALUE)
    wr.add_argument("--type", choices=("real", "unsigned", "bool", "enum", "string", "null"))
    wr.add_argument("--priority", type=int)
    wr.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    wr.add_argument("--dnet", type=int)
    wr.add_argument("--dadr")
    wr.add_argument("--timeout", type=float, default=3.0)
    wr.set_defaults(fn=cmd_ip_write)

    wk = ip_sub.add_parser("walk", help="walk a BACnet/IP device's object-list and read present values")
    wk.add_argument("target_ip")
    wk.add_argument("--device-instance", type=int)
    wk.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    wk.add_argument("--dnet", type=int)
    wk.add_argument("--dadr")
    wk.add_argument("--timeout", type=float, default=3.0)
    wk.add_argument("--csv", metavar="PATH", help="export walked object-list to CSV")
    wk.add_argument("--json", action="store_true")
    wk.set_defaults(fn=cmd_ip_walk)

    rtr = ip_sub.add_parser("routers", help="discover BACnet/IP routers (Who-Is-Router-To-Network)")
    rtr.add_argument("--broadcast", default="255.255.255.255")
    rtr.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    rtr.add_argument("--timeout", type=float, default=2.0)
    rtr.add_argument("--json", action="store_true")
    rtr.set_defaults(fn=cmd_ip_routers)

    insp = ip_sub.add_parser("inspect", help="inspect all properties, status flags, and priority array of an object")
    insp.add_argument("target_ip")
    insp.add_argument("obj_type")
    insp.add_argument("instance", type=int)
    insp.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    insp.add_argument("--dnet", type=int)
    insp.add_argument("--dadr")
    insp.add_argument("--timeout", type=float, default=3.0)
    insp.add_argument("--json", action="store_true")
    insp.set_defaults(fn=cmd_ip_inspect)

    cov = ip_sub.add_parser("cov", help="send SubscribeCOV (optionally stream incoming notifications)")
    cov.add_argument("target_ip")
    cov.add_argument("obj_type")
    cov.add_argument("instance", type=int)
    cov.add_argument("--lifetime", type=int, default=300)
    cov.add_argument("--confirmed", action="store_true")
    cov.add_argument("--listen", action="store_true", help="stay open and print COV notifications as JSONL")
    cov.add_argument("--duration", type=float, default=30.0)
    cov.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    cov.add_argument("--dnet", type=int)
    cov.add_argument("--dadr")
    cov.add_argument("--timeout", type=float, default=3.0)
    cov.set_defaults(fn=cmd_ip_cov)

    bdt = ip_sub.add_parser("bdt", help="query a BBMD Broadcast Distribution Table")
    bdt.add_argument("bbmd_ip")
    bdt.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    bdt.add_argument("--timeout", type=float, default=3.0)
    bdt.set_defaults(fn=cmd_ip_bdt)

    fdt = ip_sub.add_parser("fdt", help="query a BBMD Foreign Device Table")
    fdt.add_argument("bbmd_ip")
    fdt.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    fdt.add_argument("--timeout", type=float, default=3.0)
    fdt.set_defaults(fn=cmd_ip_fdt)

    im = ip_sub.add_parser("monitor", help="live decoded BACnet/IP packet stream in the terminal")
    _add_bip_source_args(im)
    im.add_argument("--ip", help="filter by source/destination IP")
    im.add_argument("--duration", type=float)
    im.set_defaults(fn=cmd_ip_monitor)

    isrv = ip_sub.add_parser("serve", help="live BACnet/IP web UI")
    _add_bip_source_args(isrv)
    isrv.add_argument("--host", default="127.0.0.1")
    isrv.add_argument("--http-port", type=int, default=8765)
    isrv.add_argument("--open", action="store_true")
    isrv.add_argument("--read-only", action="store_true", help="enforce server-side Read-Only Safe Mode")
    isrv.set_defaults(fn=cmd_ip_serve)

    idev = ip_sub.add_parser("device", help="act as an active BACnet/IP device with dummy points + live monitor")
    idev.add_argument("--bind", default="0.0.0.0")
    idev.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    idev.add_argument("--broadcast", default="255.255.255.255")
    idev.add_argument("--sim-peers", action="store_true", help="run on an in-memory virtual LAN with peer devices")
    idev.add_argument("--instance", type=int, default=9100)
    idev.add_argument("--name", default="BACnetIP-Laptop")
    idev.add_argument("--vendor-id", type=int, default=0)
    idev.add_argument("--points", metavar="JSON")
    idev.add_argument("--vendor-map", action="append", default=[], metavar="ID=Name")
    idev.add_argument("--record", metavar="PCAP")
    idev.add_argument("--host", default="127.0.0.1")
    idev.add_argument("--http-port", type=int, default=8765)
    idev.add_argument("--open", action="store_true")
    idev.add_argument("--headless", action="store_true")
    idev.add_argument("--duration", type=float)
    idev.set_defaults(fn=cmd_ip_device)

    rpm = ip_sub.add_parser("rpm", help="ReadPropertyMultiple from a BACnet/IP device")
    rpm.add_argument("target_ip")
    rpm.add_argument("specs", nargs="+", metavar="TYPE,INST:PROP1,PROP2")
    rpm.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    rpm.add_argument("--dnet", type=int)
    rpm.add_argument("--dadr")
    rpm.add_argument("--timeout", type=float, default=3.0)
    rpm.set_defaults(fn=cmd_ip_rpm)

    wh = ip_sub.add_parser("whohas", help="send Who-Has broadcast and collect I-Have replies")
    wh.add_argument("--name", help="object-name to search for")
    wh.add_argument("--obj", nargs=2, metavar=("TYPE", "INSTANCE"), help="object-identifier to search for")
    wh.add_argument("--broadcast", default="255.255.255.255")
    wh.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    wh.add_argument("--timeout", type=float, default=2.0)
    wh.set_defaults(fn=cmd_ip_whohas)

    ts = ip_sub.add_parser("timesync", help="broadcast BACnet TimeSynchronization")
    ts.add_argument("--target", default="255.255.255.255")
    ts.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    ts.add_argument("--utc", action="store_true")
    ts.set_defaults(fn=cmd_ip_timesync)

    pl = ip_sub.add_parser("poll", help="poll a property repeatedly and report RTT statistics")
    pl.add_argument("target_ip")
    pl.add_argument("obj_type")
    pl.add_argument("instance", type=int)
    pl.add_argument("prop_id", nargs="?", type=int, default=PROP_PRESENT_VALUE)
    pl.add_argument("--count", type=int, default=5)
    pl.add_argument("--interval", type=float, default=1.0)
    pl.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    pl.add_argument("--dnet", type=int)
    pl.add_argument("--dadr")
    pl.add_argument("--timeout", type=float, default=2.0)
    pl.set_defaults(fn=cmd_ip_poll)

    wpm = ip_sub.add_parser("wpm", help="WritePropertyMultiple (TYPE,INST=VALUE[:PRIORITY])")
    wpm.add_argument("target_ip")
    wpm.add_argument("specs", nargs="+", metavar="TYPE,INST=VALUE[:PRIORITY]")
    wpm.add_argument("--prop", type=int, default=PROP_PRESENT_VALUE)
    wpm.add_argument("--priority", type=int, default=8)
    wpm.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    wpm.add_argument("--dnet", type=int)
    wpm.add_argument("--dadr")
    wpm.add_argument("--timeout", type=float, default=3.0)
    wpm.set_defaults(fn=cmd_ip_wpm)

    tr = ip_sub.add_parser("trend", help="ReadRange from a TrendLog or buffer object")
    tr.add_argument("target_ip")
    tr.add_argument("obj_type")
    tr.add_argument("instance", type=int)
    tr.add_argument("--prop-id", type=int, default=131)
    tr.add_argument("--start", type=int, default=1)
    tr.add_argument("--count", type=int, default=10)
    tr.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    tr.add_argument("--dnet", type=int)
    tr.add_argument("--dadr")
    tr.add_argument("--timeout", type=float, default=3.0)
    tr.set_defaults(fn=cmd_ip_trend)

    al = ip_sub.add_parser("alarms", help="query active alarms (GetEventInformation / GetAlarmSummary)")
    al.add_argument("target_ip")
    al.add_argument("--summary", action="store_true")
    al.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    al.add_argument("--dnet", type=int)
    al.add_argument("--dadr")
    al.add_argument("--timeout", type=float, default=3.0)
    al.set_defaults(fn=cmd_ip_alarms)

    aka = ip_sub.add_parser("ack-alarm", help="acknowledge an active alarm")
    aka.add_argument("target_ip")
    aka.add_argument("obj_type")
    aka.add_argument("instance", type=int)
    aka.add_argument("event_state", type=int)
    aka.add_argument("--source", default="BACnetTools")
    aka.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    aka.add_argument("--dnet", type=int)
    aka.add_argument("--dadr")
    aka.add_argument("--timeout", type=float, default=3.0)
    aka.set_defaults(fn=cmd_ip_ack_alarm)

    ri = ip_sub.add_parser("reinit", help="ReinitializeDevice (requires --yes)")
    ri.add_argument("target_ip")
    ri.add_argument("state")
    ri.add_argument("--password")
    ri.add_argument("--yes", action="store_true")
    ri.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    ri.add_argument("--dnet", type=int)
    ri.add_argument("--dadr")
    ri.add_argument("--timeout", type=float, default=3.0)
    ri.set_defaults(fn=cmd_ip_reinit)

    dcc = ip_sub.add_parser("dcc", help="DeviceCommunicationControl (requires --yes)")
    dcc.add_argument("target_ip")
    dcc.add_argument("mode")
    dcc.add_argument("--duration", type=int)
    dcc.add_argument("--password")
    dcc.add_argument("--yes", action="store_true")
    dcc.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    dcc.add_argument("--dnet", type=int)
    dcc.add_argument("--dadr")
    dcc.add_argument("--timeout", type=float, default=3.0)
    dcc.set_defaults(fn=cmd_ip_dcc)

    wbdt = ip_sub.add_parser("write-bdt", help="Write-BDT to a BBMD from JSON file (requires --yes)")
    wbdt.add_argument("bbmd_ip")
    wbdt.add_argument("file")
    wbdt.add_argument("--yes", action="store_true")
    wbdt.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    wbdt.add_argument("--timeout", type=float, default=3.0)
    wbdt.set_defaults(fn=cmd_ip_write_bdt)

    dfdt = ip_sub.add_parser("delete-fdt", help="Delete-FDT-Entry on a BBMD (requires --yes)")
    dfdt.add_argument("bbmd_ip")
    dfdt.add_argument("entry_ip")
    dfdt.add_argument("--entry-port", type=int, default=DEFAULT_BIP_PORT)
    dfdt.add_argument("--yes", action="store_true")
    dfdt.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    dfdt.add_argument("--timeout", type=float, default=3.0)
    dfdt.set_defaults(fn=cmd_ip_delete_fdt)

    lg = ip_sub.add_parser("log", help="headless continuous trend logger (CSV or JSONL with rotation)")
    lg.add_argument("target_ip")
    lg.add_argument("points", nargs="+", metavar="TYPE,INST[,PROP]")
    lg.add_argument("--out", required=True)
    lg.add_argument("--interval", type=float, default=5.0)
    lg.add_argument("--count", type=int)
    lg.add_argument("--format", choices=("csv", "jsonl"), default="csv")
    lg.add_argument("--max-rows", type=int, default=50000)
    lg.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    lg.add_argument("--dnet", type=int)
    lg.add_argument("--dadr")
    lg.add_argument("--timeout", type=float, default=3.0)
    lg.set_defaults(fn=cmd_ip_log)

    topo = ip_sub.add_parser("topology", help="build network topology map (JSON, Mermaid, or SVG)")
    topo.add_argument("--broadcast", default="255.255.255.255")
    topo.add_argument("--bbmd", action="append", default=[])
    topo.add_argument("--port", type=int, default=DEFAULT_BIP_PORT)
    topo.add_argument("--timeout", type=float, default=2.0)
    topo.add_argument("--mermaid", action="store_true")
    topo.add_argument("--svg", metavar="PATH")
    topo.add_argument("--json", action="store_true")
    topo.set_defaults(fn=cmd_ip_topology)

    # Siemens APOGEE P1 / P2 subcommands
    si_p = sub.add_parser("siemens", help="Siemens APOGEE P1 (FLN RS-485) and P2 (BLN/ALN Ethernet) tools")
    si_sub = si_p.add_subparsers(dest="siemens_target", required=True)

    p1_p = si_sub.add_parser("p1", help="Siemens P1 (FLN RS-485) burst capture and analysis")
    p1_sub = p1_p.add_subparsers(dest="p1_command", required=True)

    p1c = p1_sub.add_parser("capture", help="capture P1 RS-485 bursts (default 4800 baud 8N1)")
    p1c.add_argument("--port", required=True)
    p1c.add_argument("--baud", type=int, default=4800)
    p1c.add_argument("--duration", type=float, default=15.0)
    p1c.add_argument("--gap-ms", type=float, default=12.0)
    p1c.add_argument("--out", metavar="JSONL")
    p1c.set_defaults(fn=cmd_siemens_p1_capture)

    p1a = p1_sub.add_parser("analyze", help="analyze a saved P1 JSONL burst trace")
    p1a.add_argument("trace")
    p1a.add_argument("--baud", type=int, default=4800)
    p1a.add_argument("--json", metavar="PATH")
    p1a.set_defaults(fn=cmd_siemens_p1_analyze)

    p2_p = si_sub.add_parser("p2", help="Siemens P2 (BLN/ALN Ethernet) pcap analysis and port scan")
    p2_sub = p2_p.add_subparsers(dest="p2_command", required=True)

    p2a = p2_sub.add_parser("analyze", help="analyze P2 TCP/UDP traffic in a pcap/pcapng")
    p2a.add_argument("capture")
    p2a.add_argument("--json", metavar="PATH")
    p2a.set_defaults(fn=cmd_siemens_p2_analyze)

    p2s = p2_sub.add_parser("scan", help="scan hosts/CIDRs for open Siemens P2 TCP ports")
    p2s.add_argument("targets", nargs="+", metavar="IP_OR_CIDR")
    p2s.add_argument("--ports", default="5033,5034,5400,5441,5442")
    p2s.add_argument("--timeout", type=float, default=0.5)
    p2s.add_argument("--json", action="store_true")
    p2s.set_defaults(fn=cmd_siemens_p2_scan)

    # Site profiles
    prof_p = sub.add_parser("profile", help="manage saved JSON site profiles")
    prof_sub = prof_p.add_subparsers(dest="profile_cmd", required=True)
    pr_l = prof_sub.add_parser("list", help="list saved site profiles")
    pr_l.set_defaults(fn=cmd_profile)
    pr_sh = prof_sub.add_parser("show", help="show a site profile JSON")
    pr_sh.add_argument("name")
    pr_sh.set_defaults(fn=cmd_profile)
    pr_sv = prof_sub.add_parser("save", help="save a site profile from a JSON file")
    pr_sv.add_argument("name")
    pr_sv.add_argument("file")
    pr_sv.set_defaults(fn=cmd_profile)
    pr_dl = prof_sub.add_parser("delete", help="delete a saved site profile")
    pr_dl.add_argument("name")
    pr_dl.set_defaults(fn=cmd_profile)

    # Commissioning checklists
    chk_p = sub.add_parser("checklist", help="run declarative commissioning checkout checklists")
    chk_sub = chk_p.add_subparsers(dest="checklist_cmd", required=True)
    chk_s = chk_sub.add_parser("sample", help="print or write a sample VAV checkout checklist JSON")
    chk_s.add_argument("--out", metavar="PATH")
    chk_s.set_defaults(fn=cmd_checklist)
    chk_r = chk_sub.add_parser("run", help="execute a checklist plan JSON against a live controller")
    chk_r.add_argument("plan")
    chk_r.add_argument("--html", metavar="PATH")
    chk_r.add_argument("--csv", metavar="PATH")
    chk_r.set_defaults(fn=cmd_checklist)

    # Interactive shell
    sh_p = sub.add_parser("shell", help="launch interactive BACnet field-tech REPL shell")
    sh_p.add_argument("--read-only", action="store_true")
    sh_p.set_defaults(fn=cmd_shell)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (CaptureError, ValueError, FileNotFoundError, TimeoutError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
