"""Local Engineering Workbench web server for BACnet MS/TP and BACnet/IP (stdlib only).

Binds to 127.0.0.1 by default; the API exposes raw bus/network data, so only widen --host deliberately.

Every request must name this server in `Host` and, if a browser sends `Origin`, come from
its own pages. POST and DELETE also need the per-run token from GET /api/token in the
X-BACnet-Token header. Together these stop other web sites from commanding equipment.
"""

from __future__ import annotations

import base64
import datetime
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlparse, urlsplit

from . import bacnet
from .bip.analysis import BipAnalysisConfig, analyze_bip
from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.client import (
    discover_routers,
    discover_with_meta,
    inspect_object,
    read_bdt,
    read_fdt,
    read_property,
    snapshot_controller,
    subscribe_cov,
    walk_device,
    write_property,
    write_property_multiple,
)
from .bip.compare import compare_bip
from .bip.foreign import parse_bbmd
from .bip.live import BipDeviceController, BipLiveSession, _parse_addr, udp_source, virtual_lan_source
from .bip.scenarios import BIP_SCENARIOS
from .bip.sim import simulate_bip
from .device import (
    OBJ_DEVICE,
    OBJECT_TYPE_BY_NAME,
    PROP_OBJECT_IDENTIFIER,
    PROP_PRESENT_VALUE,
    BacnetPoint,
    VirtualDevice,
)
from .doctor import list_network_interfaces, run_doctor
from .html_report import render_html_report
from .job_api import CSV_TYPE, JobApi
from .ledger import OUT_OF_SERVICE, OverrideLedger, applied_writes, hold_minutes, is_release, release_command
from .mstp.analysis import AnalysisConfig, analyze
from .mstp.compare import compare as compare_mstp
from .mstp.live import DeviceController, LiveSession, open_serial, serial_source, virtual_bus_source
from .mstp.monitor import QUIET_TYPES
from .mstp.mstp_node import MstpMasterNode, MstpNodeConfig
from .mstp.scenarios import SCENARIOS as MSTP_SCENARIOS
from .mstp.serial_io import detect_baud, list_serial_ports
from .mstp.sim import simulate
from .pcapio import parse_capture_bytes
from .profiles import delete_profile, list_profiles, save_profile
from .release_timer import ReleaseTimer, until_iso
from .siemens.adapters import parse_p2_pcap_bytes, scan_p2_hosts
from .siemens.p1 import P1Burst, analyze_p1_bursts
from .siemens.p2 import analyze_p2_packets
from .snapshot import diff_snapshots, snapshot_warnings
from .topology import build_topology, render_topology_mermaid, render_topology_svg

STATIC = resources.files(__package__) / "static"  # also works from inside a .pyz
MAX_LIMIT = 5000
MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB


def _int_param(q: dict, name: str, default: int) -> int:
    try:
        return int(q.get(name, [default])[0])
    except (TypeError, ValueError):
        return default


def _parse_obj_type(val) -> int:
    if isinstance(val, int):
        return val
    s = str(val).strip().lower()
    if s.isdigit():
        return int(s)
    if s in OBJECT_TYPE_BY_NAME:
        return OBJECT_TYPE_BY_NAME[s]
    raise ValueError(f"unknown object type: {val}")


def _parse_dadr(spec: str | None) -> bytes:
    if not spec:
        return b""
    s = str(spec).strip()
    if s.isdigit():
        return bytes([int(s)])
    return bytes.fromhex(s.replace(":", "").replace("-", ""))


def _host_allowed(host_header: str | None, bound_host: str) -> bool:
    """Accept IP literals, localhost, this machine's name, and the --host value.

    DNS rebinding needs a domain name the attacker controls, so IP literals are safe.
    """
    try:
        name = urlsplit(f"//{host_header or ''}").hostname
    except ValueError:
        return False
    if not name:
        return False
    if name in {"localhost", bound_host.lower(), socket.gethostname().lower()}:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _mstp_link(sess) -> str:
    """Name of the MS/TP trunk a session is attached to (a MAC means nothing without it)."""
    return str(getattr(sess, "source", "")).split(" (")[0]


class WorkbenchManager:
    """Holds the active live session (if any), override ledger, safe-mode flag, and last analysis."""

    def __init__(self, initial_session=None, *, read_only: bool = False, ledger: OverrideLedger | None = None):
        self._lock = threading.Lock()
        self.session = initial_session
        self._owns_session = False
        self.last_analysis: dict | None = None
        self.ledger = ledger if ledger is not None else OverrideLedger()
        self.token = secrets.token_urlsafe(32)
        self.read_only = bool(read_only)
        self.read_only_locked = bool(read_only)
        self.timer = ReleaseTimer(self.ledger, self._timed_release)
        self.jobs = JobApi(self)

    def track_write(self, *, value, value_type=None, old_value=None, confirmed: bool = True, minutes: float | None = None,
                    device: int | None = None, **slot) -> None:
        """Reflect a write in the ledger: a new override, or the release of an existing one. `minutes` limits how long it lasts."""
        if is_release(slot["prop_id"], value, value_type):
            if confirmed:
                self.ledger.release_slot(**slot)
            return
        self.ledger.record(
            ts_iso=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            old_value=old_value, new_value=value, confirmed=confirmed, until_iso=until_iso(minutes), device=device, **slot,
        )
        if minutes is not None:
            self.timer.start()

    def tracked_write(self, send, *, value, value_type=None, old_value=None, minutes: float | None = None,
                      device: int | None = None, **slot) -> dict:
        """Run `send()` and track it; an unanswered write is tracked as unconfirmed."""
        if minutes is not None and slot["prop_id"] not in (PROP_PRESENT_VALUE, OUT_OF_SERVICE):
            raise ValueError("only a value or out of service can be released later")
        timing = {"minutes": minutes, "device": device}
        try:
            res = send()
        except TimeoutError:
            self.track_write(value=value, value_type=value_type, old_value=old_value, confirmed=False, **timing, **slot)
            raise
        if res.get("ok"):
            self.track_write(value=value, value_type=value_type, old_value=old_value, **timing, **slot)
        return res

    def _timed_release(self, e: dict) -> None:
        """Release one entry later on, when the address may have moved to another device."""
        if e["transport"] == "ip" and e["device"] is not None:
            where = {"target_port": int(e["port"] or DEFAULT_BIP_PORT), "dnet": e["dnet"], "dadr": _parse_dadr(e["dadr"])}
            who = read_property(str(e["target"]), OBJ_DEVICE, e["device"], PROP_OBJECT_IDENTIFIER, **where)
            if not who.get("ok") or who.get("value") != (OBJ_DEVICE, e["device"]):
                raise ValueError(f"{e['target']} is no longer device {e['device']}")
        self._send_release(e)

    def _send_release(self, e: dict) -> None:
        cmd = release_command(e)
        if e["transport"] == "mstp":
            sess = self.get_session()
            if sess is None or getattr(sess, "protocol", "") != "mstp" or sess.device is None:
                raise ValueError("no active MS/TP session")
            if e["link"] and e["link"] != _mstp_link(sess):
                raise ValueError(f"written on MS/TP trunk {e['link']}, but {_mstp_link(sess)} is active")
            res = sess.device.write_peer_property(
                int(e["target"]), _parse_obj_type(e["obj_type"]), int(e["instance"]), int(e["prop_id"]),
                cmd["value"], value_type=cmd["value_type"], priority=cmd["priority"],
            )
        else:
            res = write_property(
                str(e["target"]), _parse_obj_type(e["obj_type"]), int(e["instance"]), cmd["value"],
                prop_id=int(e["prop_id"]), value_type=cmd["value_type"], priority=cmd["priority"],
                target_port=int(e["port"] or DEFAULT_BIP_PORT), dnet=e["dnet"], dadr=_parse_dadr(e["dadr"]),
            )
        if not res.get("ok"):
            raise ValueError(res.get("error") or "write failed")

    def release_overrides(self, ids: list[int] | None = None) -> dict:
        """Release active overrides: the given ids, or everything written in this session.

        Entries from earlier sessions need explicit ids, because the same address may
        be a different controller if this computer has moved to another site.
        """
        self.jobs.close()  # a running test would command its points again
        entries = self.ledger.active()
        if ids is None:
            chosen = [e for e in entries if e["this_session"]]
        else:
            wanted = {int(i) for i in ids}
            chosen = [e for e in entries if e["id"] in wanted]
        released: list[int] = []
        failed: list[dict] = []
        for e in chosen:
            if e["id"] not in {a["id"] for a in self.ledger.active()}:
                released.append(e["id"])  # an earlier release covered the same priority slot
                continue
            slot = {k: e[k] for k in (
                "transport", "target", "port", "dnet", "dadr", "obj_type", "instance", "prop_id", "priority", "link",
            )}
            try:
                self._send_release(e)
            except Exception as exc:  # keep going: one dead controller must not block the rest
                failed.append({"id": e["id"], "error": str(exc)})
                continue
            self.ledger.release_slot(**slot)
            released.append(e["id"])
        return {
            "ok": not failed,
            "released": released,
            "failed": failed,
            "not_attempted": [e["id"] for e in entries if e not in chosen],
        }

    def get_session(self):
        with self._lock:
            return self.session

    def start_session(self, params: dict) -> dict:
        mode = str(params.get("mode") or "bip-virtual")
        baud = int(params.get("baud") or 38400)
        mac = int(params.get("mac") or 120)
        instance = int(params.get("instance") or (9000 + mac if mode.startswith("mstp") else 9100))
        name = str(params.get("name") or f"BACnet-Workbench-{instance}")
        bind_ip = str(params.get("bind") or "0.0.0.0")
        udp_port = int(params.get("udp_port") or DEFAULT_BIP_PORT)
        serial_port = str(params.get("port") or "").strip()

        if mode == "mstp-virtual":
            dev = VirtualDevice(instance=instance, name=name)
            ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=mac), dev))
            sess = LiveSession(f"virtual-bus (MAC {mac})", baud, dict(bacnet.VENDOR_NAMES), device=ctrl)
            target = virtual_bus_source(ctrl)
        elif mode == "mstp-serial":
            if not serial_port:
                raise ValueError("serial port is required (e.g. COM3)")
            ser = open_serial(serial_port, baud)
            sess = LiveSession(f"{serial_port}", baud, dict(bacnet.VENDOR_NAMES))
            target = serial_source(ser)
        elif mode == "bip-virtual":
            dev = VirtualDevice(instance=instance, name=name)
            ctrl = BipDeviceController(dev, local_ip="127.0.0.1", local_port=udp_port)
            sess = BipLiveSession(f"virtual-lan (Device,{instance})", dict(bacnet.VENDOR_NAMES), device=ctrl)
            target = virtual_lan_source(ctrl)
        elif mode == "bip-udp":
            bbmd = parse_bbmd(params.get("bbmd"))
            via = f" via BBMD {bbmd[0]}:{bbmd[1]}" if bbmd else ""
            sess = BipLiveSession(f"udp {bind_ip}:{udp_port}{via}", dict(bacnet.VENDOR_NAMES))
            target = udp_source(bind_ip, udp_port, bbmd)
        else:
            raise ValueError(f"unknown session mode: {mode}")

        with self._lock:
            old = self.session
            owns_old = self._owns_session
            self.session = sess
            self._owns_session = True
        if old is not None and owns_old:
            old.stop()
        sess.start(target)
        return sess.snapshot()

    def stop_session(self) -> dict:
        with self._lock:
            sess = self.session
            if sess is not None and self._owns_session:
                sess.stop()
            self.session = None
            self._owns_session = False
        return {"ok": True, "active": False}


def make_handler(session_or_mgr):
    mgr = session_or_mgr if isinstance(session_or_mgr, WorkbenchManager) else WorkbenchManager(session_or_mgr)
    jobs = mgr.jobs

    def _track_wpm(body: dict, writes: list[tuple], port: int, dnet: int | None, res: dict | None) -> None:
        for (ot, inst, prop, val, vtype, prio), confirmed in applied_writes(writes, res):
            mgr.track_write(
                value=val, value_type=vtype, confirmed=confirmed, transport="ip", target=str(body["target_ip"]),
                port=port, dnet=dnet, dadr=str(body.get("dadr") or ""), obj_type=ot, instance=inst,
                prop_id=prop, priority=prio,
            )

    def _ip_slot(body: dict) -> dict:
        return {
            "transport": "ip",
            "target": str(body["target_ip"]),
            "port": int(body.get("port") or DEFAULT_BIP_PORT),
            "dnet": int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
            "dadr": str(body.get("dadr") or ""),
            "obj_type": body["obj_type"],
            "instance": int(body["instance"]),
            "prop_id": int(body.get("prop_id", PROP_PRESENT_VALUE)),
        }

    class Handler(BaseHTTPRequestHandler):
        server_version = "bacnet-tools"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _read_bytes(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def _read_json(self) -> dict:
            raw = self._read_bytes()
            return json.loads(raw.decode("utf-8")) if raw else {}

        def _guard(self, *, mutating: bool = False) -> bool:
            """Refuse requests that did not come from this server's own pages or a local script."""
            host = self.headers.get("Host")
            origin = self.headers.get("Origin")
            token = self.headers.get("X-BACnet-Token") or ""
            if not _host_allowed(host, str(getattr(self.server, "bound_host", ""))):
                error = "unrecognized Host header"
            elif origin is not None and urlsplit(origin).netloc.lower() != str(host).lower():
                error = "cross-origin request refused"
            elif mutating and not hmac.compare_digest(token.encode(), mgr.token.encode()):
                error = "missing or expired X-BACnet-Token (get one from /api/token, or reload the page)"
            else:
                return True
            length = int(self.headers.get("Content-Length", "0") or 0)
            if 0 < length <= 1024 * 1024:
                self.rfile.read(length)  # let small clients read the refusal instead of a reset
            self._json({"error": error}, 403)
            return False

        def do_GET(self):  # noqa: N802
            if not self._guard():
                return
            url = urlparse(self.path)
            q = parse_qs(url.query)
            sess = mgr.get_session()

            if url.path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/styles.css":
                self._send(200, (STATIC / "styles.css").read_bytes(), "text/css; charset=utf-8")
            elif url.path == "/app.js":
                self._send(200, (STATIC / "app.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/job":
                self._send(200, (STATIC / "job.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/job.js":
                self._send(200, (STATIC / "job.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/closeout.js":
                self._send(200, (STATIC / "closeout.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/balance.js":
                self._send(200, (STATIC / "balance.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/vav.js":
                self._send(200, (STATIC / "vav.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/group.js":
                self._send(200, (STATIC / "group.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/team.js":
                self._send(200, (STATIC / "team.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path == "/startup.js":
                self._send(200, (STATIC / "startup.js").read_bytes(), "application/javascript; charset=utf-8")
            elif url.path.startswith("/api/job"):
                try:
                    payload, filename = jobs.get(url.path, q)
                except KeyError as exc:
                    self._json({"error": f"missing {exc}"}, 400)
                except LookupError:
                    self._json({"error": "not found"}, 404)
                except (ValueError, OSError) as exc:
                    self._json({"error": str(exc)}, 400)
                else:
                    if filename is None:
                        self._json(payload)
                    elif filename.endswith(".html"):  # opens in a tab, and keeps its name when saved
                        self._send(200, payload.encode("utf-8"), "text/html; charset=utf-8",
                                   {"Content-Disposition": f'inline; filename="{filename}"'})
                    else:
                        self._send(200, payload.encode("utf-8"), CSV_TYPE,
                                   {"Content-Disposition": f'attachment; filename="{filename}"'})
            elif url.path == "/api/doctor":
                self._json(run_doctor())
            elif url.path == "/api/token":
                self._json({"token": mgr.token})
            elif url.path == "/api/safe-mode":
                self._json({"read_only": mgr.read_only, "locked": mgr.read_only_locked})
            elif url.path == "/api/ledger":
                timed = mgr.timer.status()
                active = [{**e, **timed.get(e["id"], {"left": None, "release_error": ""})} for e in mgr.ledger.active()]
                self._json({
                    "entries": mgr.ledger.all_entries(), "active": active,
                    "active_count": len(active), "error": mgr.ledger.error,
                })
            elif url.path == "/api/ledger.csv":
                self._send(200, mgr.ledger.to_csv().encode("utf-8"), "text/csv; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="override-ledger.csv"'})
            elif url.path == "/api/profiles":
                self._json({"profiles": list_profiles()})
            elif url.path == "/api/frames/stream":
                since = _int_param(q, "since", 0)
                hide_quiet = q.get("hide_quiet", ["0"])[0] == "1"
                max_events = _int_param(q, "max_events", 0)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                sent = 0
                try:
                    for _ in range(120):
                        cur = mgr.get_session()
                        if cur is None:
                            self.wfile.write(b": idle\n\n")
                            self.wfile.flush()
                            if max_events > 0:
                                break
                            time.sleep(0.5)
                            continue
                        entries, last = cur.entries_since(since, 500)
                        if entries:
                            since = last
                            if getattr(cur, "protocol", "mstp") == "mstp" and hide_quiet:
                                entries = [e for e in entries if e["type_id"] not in QUIET_TYPES or not e["ok"]]
                            if entries:
                                payload = json.dumps({"frames": entries, "last": last})
                                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                                self.wfile.flush()
                                sent += 1
                                if max_events > 0 and sent >= max_events:
                                    break
                        else:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                            if max_events > 0 and sent >= max_events:
                                break
                        time.sleep(0.25)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            elif url.path == "/api/ports":
                self._json({"ports": list_serial_ports()})
            elif url.path == "/api/network":
                self._json({"interfaces": list_network_interfaces()})
            elif url.path == "/api/state":
                if sess is None:
                    self._json({
                        "active": False, "protocol": "idle", "frames": 0, "frames_per_s": 0.0,
                        "utilization_pct": 0.0, "kbps": 0.0, "crc_errors": 0, "noise_bytes": 0,
                        "nodes": [], "services": {}, "source": "no active session", "error": None, "finished": False,
                    })
                else:
                    snap = sess.snapshot()
                    snap["active"] = True
                    self._json(snap)
            elif url.path == "/api/frames":
                if sess is None:
                    self._json({"frames": [], "last": 0})
                    return
                since = _int_param(q, "since", 0)
                limit = max(1, min(_int_param(q, "limit", 2000), MAX_LIMIT))
                entries, last = sess.entries_since(since, limit)
                if getattr(sess, "protocol", "mstp") == "mstp" and q.get("hide_quiet", ["0"])[0] == "1":
                    entries = [e for e in entries if e["type_id"] not in QUIET_TYPES or not e["ok"]]
                self._json({"frames": entries, "last": last})
            elif url.path == "/api/export.pcap":
                if sess is None:
                    self._json({"error": "no active session"}, 400)
                    return
                fname = "bip-live.pcap" if getattr(sess, "protocol", "mstp") == "bacnet-ip" else "mstp-live.pcap"
                self._send(200, sess.export_pcap(), "application/vnd.tcpdump.pcap",
                           {"Content-Disposition": f'attachment; filename="{fname}"'})
            elif url.path == "/api/analyze":
                if sess is None:
                    if mgr.last_analysis is not None:
                        self._json(mgr.last_analysis)
                    else:
                        self._json({"error": "no frames captured yet"})
                else:
                    res = sess.analyze_buffered()
                    if "error" not in res:
                        mgr.last_analysis = res
                    self._json(res)
            elif url.path == "/api/report.html":
                res = mgr.last_analysis
                if res is None and sess is not None:
                    buf = sess.analyze_buffered()
                    if "error" not in buf:
                        res = buf
                if res is None:
                    self._send(400, b"No analysis available yet. Run a capture or upload a pcap first.", "text/plain")
                    return
                html_doc = render_html_report(res).encode("utf-8")
                self._send(200, html_doc, "text/html; charset=utf-8",
                           {"Content-Disposition": 'inline; filename="bacnet-report.html"'})
            else:
                self._json({"error": "not found"}, 404)

        def do_DELETE(self):  # noqa: N802
            if not self._guard(mutating=True):
                return
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/api/profiles":
                name = (q.get("name", [""])[0] or "").strip()
                if not name:
                    self._json({"error": "name parameter required"}, 400)
                    return
                try:
                    ok = delete_profile(name)
                    self._json({"ok": ok})
                except ValueError as exc:
                    self._json({"error": str(exc)}, 400)
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self):  # noqa: N802
            if not self._guard(mutating=True):
                return
            url = urlparse(self.path)
            q = parse_qs(url.query)
            sess = mgr.get_session()

            try:
                if url.path == "/api/analyze/upload":
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if length > MAX_UPLOAD_BYTES:
                        self._json({"error": f"upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"}, 413)
                        return
                    raw = self._read_bytes()
                    if not raw:
                        raise ValueError("empty upload")
                    baud = _int_param(q, "baud", 38400)
                    label = (q.get("label", ["uploaded.pcap"])[0]) or "uploaded.pcap"
                    cap = parse_capture_bytes(raw, path=label)
                    if cap.protocol == "bacnet-ip":
                        res = analyze_bip(cap.packets, BipAnalysisConfig(), label=label)
                    else:
                        res = analyze(cap.frames, AnalysisConfig(baud=baud), label=label)
                    mgr.last_analysis = res
                    self._json(res)
                    return

                body = self._read_json()

                if url.path == "/api/safe-mode":
                    if mgr.read_only_locked:
                        self._json({"error": "safe mode is locked on by server flag --read-only"}, 403)
                        return
                    mgr.read_only = bool(body.get("read_only", mgr.read_only))
                    self._json({"ok": True, "read_only": mgr.read_only, "locked": mgr.read_only_locked})
                    return

                if url.path.startswith("/api/job"):
                    try:
                        self._json(jobs.post(url.path, body))
                    except PermissionError as exc:
                        self._json({"error": str(exc)}, 403)
                    except KeyError as exc:
                        self._json({"error": f"missing {exc}"}, 400)
                    except LookupError:
                        self._json({"error": "not found"}, 404)
                    return

                mutating_paths = {
                    "/api/ip/write", "/api/ip/relinquish", "/api/ip/wpm",
                    "/api/mstp/write", "/api/mstp/relinquish", "/api/device/write",
                }
                if url.path in mutating_paths and mgr.read_only:
                    self._json({"error": "server is in Read-Only Safe Mode"}, 403)
                    return

                if url.path == "/api/profiles":
                    name = str(body.get("name") or "").strip()
                    if not name:
                        raise ValueError("profile name is required")
                    data = body.get("data") if isinstance(body.get("data"), dict) else body
                    path = save_profile(name, data)
                    self._json({"ok": True, "name": name, "path": str(path)})
                    return

                if url.path == "/api/ledger/release-all":
                    if mgr.read_only_locked:
                        self._json({"error": "server is locked in Read-Only Safe Mode"}, 403)
                        return
                    self._json(mgr.release_overrides(body.get("ids")))
                    return

                if url.path == "/api/ledger/dismiss":
                    self._json({"ok": True, "dismissed": mgr.ledger.dismiss(list(body["ids"]))})
                    return

                if url.path == "/api/analyze/compare":
                    baud = int(body.get("baud") or 38400)
                    if body.get("scenario_a") and body.get("scenario_b"):
                        sa, sb = str(body["scenario_a"]), str(body["scenario_b"])
                        dur = float(body.get("duration_s") or 30.0)
                        seed = int(body.get("seed") or 1)
                        if sa in MSTP_SCENARIOS and sb in MSTP_SCENARIOS:
                            ra = analyze(simulate(MSTP_SCENARIOS[sa](seed=seed, duration_s=dur)), AnalysisConfig(baud=baud), label=sa)
                            rb = analyze(simulate(MSTP_SCENARIOS[sb](seed=seed, duration_s=dur)), AnalysisConfig(baud=baud), label=sb)
                            self._json({"ok": True, "protocol": "mstp", "comparison": compare_mstp(ra, rb)})
                            return
                        if sa in BIP_SCENARIOS and sb in BIP_SCENARIOS:
                            ra = analyze_bip(simulate_bip(BIP_SCENARIOS[sa](seed=seed, duration_s=dur)), BipAnalysisConfig(), label=sa)
                            rb = analyze_bip(simulate_bip(BIP_SCENARIOS[sb](seed=seed, duration_s=dur)), BipAnalysisConfig(), label=sb)
                            self._json({"ok": True, "protocol": "bacnet-ip", "comparison": compare_bip(ra, rb)})
                            return
                        raise ValueError("scenarios must both be MS/TP or both be BACnet/IP")
                    raw_a = base64.b64decode(body["a_b64"])
                    raw_b = base64.b64decode(body["b_b64"])
                    ca = parse_capture_bytes(raw_a, path=str(body.get("label_a") or "before.pcap"))
                    cb = parse_capture_bytes(raw_b, path=str(body.get("label_b") or "after.pcap"))
                    if ca.protocol != cb.protocol:
                        raise ValueError(f"cannot compare {ca.protocol} with {cb.protocol}")
                    if ca.protocol == "bacnet-ip":
                        ra = analyze_bip(ca.packets, BipAnalysisConfig(), label=str(body.get("label_a") or "before"))
                        rb = analyze_bip(cb.packets, BipAnalysisConfig(), label=str(body.get("label_b") or "after"))
                        self._json({"ok": True, "protocol": "bacnet-ip", "comparison": compare_bip(ra, rb)})
                    else:
                        ra = analyze(ca.frames, AnalysisConfig(baud=baud), label=str(body.get("label_a") or "before"))
                        rb = analyze(cb.frames, AnalysisConfig(baud=baud), label=str(body.get("label_b") or "after"))
                        self._json({"ok": True, "protocol": "mstp", "comparison": compare_mstp(ra, rb)})
                    return

                if url.path == "/api/ip/topology":
                    routers = body.get("routers")
                    devices = body.get("devices")
                    bdt_map = body.get("bdt_map") or {}
                    if routers is None and devices is None:
                        bcast = str(body.get("broadcast") or "255.255.255.255")
                        tport = int(body.get("port") or DEFAULT_BIP_PORT)
                        timeout = float(body.get("timeout") or 1.5)
                        routers = discover_routers(broadcast_ip=bcast, target_port=tport, timeout=timeout)
                        devices, _ = discover_with_meta(broadcast_ip=bcast, target_port=tport, timeout=timeout)
                    topo = build_topology(routers=routers, devices=devices, bdt_map=bdt_map, analysis=mgr.last_analysis)
                    self._json({
                        "ok": True,
                        "topology": topo,
                        "mermaid": render_topology_mermaid(topo),
                        "svg": render_topology_svg(topo),
                    })
                    return

                if url.path == "/api/ip/wpm":
                    writes = [
                        (
                            _parse_obj_type(w["obj_type"]),
                            int(w["instance"]),
                            int(w.get("prop_id", PROP_PRESENT_VALUE)),
                            w["value"],
                            w.get("value_type"),
                            int(w["priority"]) if w.get("priority") not in (None, "") else None,
                        )
                        for w in body.get("writes", [])
                    ]
                    dnet = int(body["dnet"]) if body.get("dnet") not in (None, "") else None
                    port = int(body.get("port") or DEFAULT_BIP_PORT)
                    res = None
                    try:
                        res = write_property_multiple(
                            str(body["target_ip"]), writes,
                            target_port=port,
                            timeout=float(body.get("timeout") or 3.0),
                            dnet=dnet,
                            dadr=_parse_dadr(body.get("dadr")),
                        )
                    except TimeoutError:
                        _track_wpm(body, writes, port, dnet, None)
                        raise
                    _track_wpm(body, writes, port, dnet, res)
                    self._json(res)
                    return

                if url.path == "/api/siemens/p1/analyze":
                    text = str(body.get("jsonl") or "")
                    baud = int(body.get("baud") or 4800)
                    bursts = []
                    for line in text.splitlines():
                        if not line.strip():
                            continue
                        obj = json.loads(line)
                        hex_str = obj.get("hex") or obj.get("data") or ""
                        bursts.append(P1Burst(int(obj.get("ts_ns", 0)), bytes.fromhex(str(hex_str)), float(obj.get("gap_before_ms", 0.0))))
                    self._json({"ok": True, "result": analyze_p1_bursts(bursts, baud=baud)})
                    return

                if url.path == "/api/siemens/p2/analyze":
                    raw = base64.b64decode(body.get("pcap_b64") or "")
                    pkts = parse_p2_pcap_bytes(raw)
                    self._json({"ok": True, "result": analyze_p2_packets(pkts)})
                    return

                if url.path == "/api/siemens/p2/scan":
                    targets = list(body.get("targets") or [])
                    ports = tuple(int(p) for p in (body.get("ports") or [5033, 5034, 5400, 5441, 5442]))
                    timeout = float(body.get("timeout") or 0.5)
                    self._json({"ok": True, "hosts": scan_p2_hosts(targets, ports=ports, timeout=timeout)})
                    return

                if url.path == "/api/session/start":
                    self._json({"ok": True, "state": mgr.start_session(body)})
                    return
                if url.path == "/api/session/stop":
                    self._json(mgr.stop_session())
                    return
                if url.path == "/api/mstp/autobaud":
                    port = str(body.get("port") or "").strip()
                    if not port:
                        raise ValueError("serial port is required")
                    sample_s = float(body.get("sample_s") or 1.0)
                    ranked = detect_baud(port, sample_s=sample_s)
                    best = ranked[0]["baud"] if ranked and ranked[0]["valid_frames"] > 0 else None
                    self._json({"ok": True, "recommended": best, "results": ranked})
                    return
                if url.path == "/api/analyze/scenario":
                    scn = str(body.get("scenario") or "bip-clean")
                    dur = float(body.get("duration_s") or 30.0)
                    seed = int(body.get("seed") or 1)
                    if scn in MSTP_SCENARIOS:
                        frames = simulate(MSTP_SCENARIOS[scn](seed=seed, duration_s=dur))
                        res = analyze(frames, AnalysisConfig(), label=scn)
                    elif scn in BIP_SCENARIOS:
                        pkts = simulate_bip(BIP_SCENARIOS[scn](seed=seed, duration_s=dur))
                        res = analyze_bip(pkts, BipAnalysisConfig(), label=scn)
                    else:
                        raise ValueError(f"unknown scenario: {scn}")
                    mgr.last_analysis = res
                    self._json(res)
                    return

                # BACnet/IP Explorer client endpoints
                if url.path == "/api/ip/discover":
                    req_port = int(body["port"]) if body.get("port") not in (None, "") else DEFAULT_BIP_PORT
                    devs, fallback = discover_with_meta(
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        port=req_port,
                        broadcast_ip=str(body.get("broadcast") or "255.255.255.255"),
                        target_port=int(body.get("target_port") or DEFAULT_BIP_PORT),
                        low=int(body["low"]) if body.get("low") not in (None, "") else None,
                        high=int(body["high"]) if body.get("high") not in (None, "") else None,
                        timeout=float(body.get("timeout") or 2.0),
                        bbmd=parse_bbmd(body.get("bbmd")),
                    )
                    self._json({"ok": True, "devices": devs, "fallback_port": fallback})
                    return
                if url.path == "/api/ip/routers":
                    rtrs = discover_routers(
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        broadcast_ip=str(body.get("broadcast") or "255.255.255.255"),
                        target_port=int(body.get("target_port") or DEFAULT_BIP_PORT),
                        timeout=float(body.get("timeout") or 2.0),
                    )
                    self._json({"ok": True, "routers": rtrs})
                    return
                if url.path == "/api/ip/inspect":
                    res = inspect_object(
                        str(body["target_ip"]),
                        _parse_obj_type(body["obj_type"]),
                        int(body["instance"]),
                        target_port=int(body.get("port") or DEFAULT_BIP_PORT),
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        timeout=float(body.get("timeout") or 3.0),
                        dnet=int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
                        dadr=_parse_dadr(body.get("dadr")),
                    )
                    self._json({"ok": True, "object": res})
                    return
                if url.path == "/api/ip/cov":
                    res = subscribe_cov(
                        str(body["target_ip"]),
                        _parse_obj_type(body["obj_type"]),
                        int(body["instance"]),
                        confirmed=bool(body.get("confirmed", False)),
                        lifetime_s=int(body.get("lifetime_s") or 300),
                        target_port=int(body.get("port") or DEFAULT_BIP_PORT),
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        timeout=float(body.get("timeout") or 3.0),
                        dnet=int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
                        dadr=_parse_dadr(body.get("dadr")),
                    )
                    self._json(res)
                    return
                if url.path == "/api/ip/relinquish":
                    prio = int(body.get("priority") or 8)
                    res = write_property(
                        str(body["target_ip"]),
                        _parse_obj_type(body["obj_type"]),
                        int(body["instance"]),
                        0,
                        prop_id=int(body.get("prop_id", PROP_PRESENT_VALUE)),
                        value_type="null",
                        priority=prio,
                        target_port=int(body.get("port") or DEFAULT_BIP_PORT),
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        timeout=float(body.get("timeout") or 3.0),
                        dnet=int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
                        dadr=_parse_dadr(body.get("dadr")),
                    )
                    if res.get("ok"):
                        mgr.ledger.release_slot(**_ip_slot(body), priority=prio)
                    self._json(res)
                    return
                if url.path == "/api/ip/walk":
                    res = walk_device(
                        str(body["target_ip"]),
                        device_instance=int(body["device_instance"]) if body.get("device_instance") else None,
                        target_port=int(body.get("port") or DEFAULT_BIP_PORT),
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        timeout=float(body.get("timeout") or 3.0),
                        dnet=int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
                        dadr=_parse_dadr(body.get("dadr")),
                    )
                    self._json({"ok": True, "device": res})
                    return
                if url.path == "/api/ip/snapshot":
                    snap = snapshot_controller(
                        str(body["target_ip"]),
                        device_instance=int(body["device_instance"]) if body.get("device_instance") else None,
                        target_port=int(body.get("port") or DEFAULT_BIP_PORT),
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        timeout=float(body.get("timeout") or 3.0),
                        dnet=int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
                        dadr=_parse_dadr(body.get("dadr")),
                    )
                    self._json({"ok": True, "snapshot": snap})
                    return
                if url.path == "/api/snapshot/diff":
                    changes = diff_snapshots(body["before"], body["after"])
                    self._json({
                        "ok": True, "changes": changes,
                        "warnings": snapshot_warnings(body["before"], body["after"]),
                    })
                    return
                if url.path == "/api/ip/read":
                    res = read_property(
                        str(body["target_ip"]),
                        _parse_obj_type(body["obj_type"]),
                        int(body["instance"]),
                        int(body.get("prop_id", PROP_PRESENT_VALUE)),
                        target_port=int(body.get("port") or DEFAULT_BIP_PORT),
                        bind_ip=str(body.get("bind") or "0.0.0.0"),
                        timeout=float(body.get("timeout") or 3.0),
                        dnet=int(body["dnet"]) if body.get("dnet") not in (None, "") else None,
                        dadr=_parse_dadr(body.get("dadr")),
                    )
                    self._json(res)
                    return
                if url.path == "/api/ip/write":
                    prio = int(body["priority"]) if body.get("priority") not in (None, "") else None
                    slot = _ip_slot(body)
                    vtype = body.get("value_type") or None
                    minutes = hold_minutes(body.get("minutes"))
                    res = mgr.tracked_write(
                        lambda: write_property(
                            slot["target"],
                            _parse_obj_type(body["obj_type"]),
                            slot["instance"],
                            body["value"],
                            prop_id=slot["prop_id"],
                            value_type=vtype,
                            priority=prio,
                            target_port=slot["port"],
                            bind_ip=str(body.get("bind") or "0.0.0.0"),
                            timeout=float(body.get("timeout") or 3.0),
                            dnet=slot["dnet"],
                            dadr=_parse_dadr(body.get("dadr")),
                        ),
                        value=body["value"], value_type=vtype, old_value=body.get("old_value"), priority=prio, minutes=minutes,
                        device=int(body["device_instance"]) if body.get("device_instance") not in (None, "") else None, **slot,
                    )
                    self._json(res)
                    return
                if url.path == "/api/ip/bdt":
                    self._json({"ok": True, "entries": read_bdt(str(body["bbmd_ip"]), target_port=int(body.get("port") or DEFAULT_BIP_PORT))})
                    return
                if url.path == "/api/ip/fdt":
                    self._json({"ok": True, "entries": read_fdt(str(body["bbmd_ip"]), target_port=int(body.get("port") or DEFAULT_BIP_PORT))})
                    return

                # MS/TP Direct Object Browser endpoints (uses active MS/TP DeviceController)
                if url.path.startswith("/api/mstp/") and url.path != "/api/mstp/autobaud":
                    if sess is None or getattr(sess, "protocol", "") != "mstp" or sess.device is None:
                        self._json({"error": "start an active MS/TP session first (Tools -> Start / Switch Session)"}, 400)
                        return
                    if url.path == "/api/mstp/discover":
                        devs = sess.device.discover_devices(timeout=float(body.get("timeout") or 1.5))
                        self._json({"ok": True, "devices": devs})
                        return
                    if url.path == "/api/mstp/walk":
                        raw_dst = body["dst"] if body.get("dst") not in (None, "") else body.get("target_ip")
                        dst = int(raw_dst)
                        di = int(body["device_instance"]) if body.get("device_instance") else None
                        dev_info = sess.device.walk_peer(dst, device_instance=di, timeout=float(body.get("timeout") or 3.0))
                        self._json({"ok": True, "device": dev_info})
                        return
                    if url.path == "/api/mstp/inspect":
                        raw_dst = body["dst"] if body.get("dst") not in (None, "") else body.get("target_ip")
                        dst = int(raw_dst)
                        obj = sess.device.inspect_peer_object(
                            dst, _parse_obj_type(body["obj_type"]), int(body["instance"]),
                            timeout=float(body.get("timeout") or 3.0),
                        )
                        self._json({"ok": True, "object": obj})
                        return
                    if url.path == "/api/mstp/write":
                        raw_dst = body["dst"] if body.get("dst") not in (None, "") else body.get("target_ip")
                        dst = int(raw_dst)
                        prop = int(body.get("prop_id", PROP_PRESENT_VALUE))
                        prio = int(body["priority"]) if body.get("priority") not in (None, "") else None
                        vtype = body.get("value_type") or None
                        minutes = hold_minutes(body.get("minutes"))
                        res = mgr.tracked_write(
                            lambda: sess.device.write_peer_property(
                                dst, _parse_obj_type(body["obj_type"]), int(body["instance"]), prop, body["value"],
                                value_type=vtype, priority=prio, timeout=float(body.get("timeout") or 3.0),
                            ),
                            value=body["value"], value_type=vtype, old_value=body.get("old_value"),
                            transport="mstp", target=str(dst), link=_mstp_link(sess), obj_type=body["obj_type"],
                            instance=int(body["instance"]), prop_id=prop, priority=prio, minutes=minutes,
                        )
                        self._json(res)
                        return
                    if url.path == "/api/mstp/relinquish":
                        raw_dst = body["dst"] if body.get("dst") not in (None, "") else body.get("target_ip")
                        dst = int(raw_dst)
                        prop = int(body.get("prop_id", PROP_PRESENT_VALUE))
                        prio = int(body.get("priority") or 8)
                        res = sess.device.write_peer_property(
                            dst, _parse_obj_type(body["obj_type"]), int(body["instance"]), prop, 0,
                            value_type="null",
                            priority=prio,
                            timeout=float(body.get("timeout") or 3.0),
                        )
                        if res.get("ok"):
                            mgr.ledger.release_slot(
                                transport="mstp", target=str(dst), link=_mstp_link(sess), obj_type=body["obj_type"],
                                instance=int(body["instance"]), prop_id=prop, priority=prio,
                            )
                        self._json(res)
                        return

                # Active Virtual Device endpoints
                if sess is None or sess.device is None:
                    self._json({"error": "no active BACnet device attached to this session"}, 400)
                    return
                is_bip = getattr(sess, "protocol", "mstp") == "bacnet-ip"
                if url.path == "/api/device/point":
                    otype = _parse_obj_type(body.get("obj_type"))
                    inst = int(body["instance"])
                    if body.get("create"):
                        pt = BacnetPoint(
                            otype,
                            inst,
                            str(body.get("name") or f"Point_{otype}_{inst}"),
                            body.get("value", 0.0),
                            units=int(body.get("units", 95)),
                            writable=bool(body.get("writable", True)),
                            description=str(body.get("description", "")),
                        )
                        self._json({"ok": True, "point": sess.device.add_point(pt)})
                    else:
                        oos = body.get("out_of_service")
                        pt = sess.device.set_point(
                            otype,
                            inst,
                            body.get("value"),
                            out_of_service=(bool(oos) if oos is not None else None),
                        )
                        self._json({"ok": True, "point": pt})
                elif url.path == "/api/device/whois":
                    low = int(body["low"]) if body.get("low") not in (None, "") else None
                    high = int(body["high"]) if body.get("high") not in (None, "") else None
                    sess.device.send_who_is(low, high)
                    self._json({"ok": True})
                elif url.path == "/api/device/read":
                    dst = str(body["dst"]).strip() if is_bip else int(body["dst"])
                    otype = _parse_obj_type(body.get("obj_type"))
                    inst = int(body["instance"])
                    prop = int(body.get("prop_id", PROP_PRESENT_VALUE))
                    iid = sess.device.send_read_property(dst, otype, inst, prop)
                    self._json({"ok": True, "invoke_id": iid})
                elif url.path == "/api/device/write":
                    dst = str(body["dst"]).strip() if is_bip else int(body["dst"])
                    otype = _parse_obj_type(body.get("obj_type"))
                    inst = int(body["instance"])
                    prop = int(body.get("prop_id", PROP_PRESENT_VALUE))
                    val = body["value"]
                    vtype = body.get("value_type")
                    prio = int(body["priority"]) if body.get("priority") not in (None, "") else None
                    iid = sess.device.send_write_property(dst, otype, inst, prop, val, vtype, prio)
                    where = {"transport": "mstp", "target": str(dst), "link": _mstp_link(sess)}
                    if is_bip:
                        ip, port = _parse_addr(dst, sess.device.local_port)
                        where = {"transport": "ip", "target": ip, "port": port}
                    if not (is_bip and str(sess.source).startswith("virtual-lan")):  # simulated peers have no real IP
                        mgr.track_write(
                            value=val, value_type=vtype, confirmed=False,
                            obj_type=otype, instance=inst, prop_id=prop, priority=prio, **where,
                        )
                    self._json({"ok": True, "invoke_id": iid})
                else:
                    self._json({"error": "not found"}, 404)
            except (KeyError, ValueError, TypeError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                self._json({"error": str(exc)}, 400)

    return Handler


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    workbench_mgr: WorkbenchManager | None = None  # not set yet if the port could not be opened

    def server_close(self) -> None:
        if self.workbench_mgr is not None:
            self.workbench_mgr.jobs.shutdown()  # releases whatever a running test has commanded
            self.workbench_mgr.timer.close()
        super().server_close()


def make_server(
    session, host: str = "127.0.0.1", port: int = 8765, *, read_only: bool = False, ledger: OverrideLedger | None = None
) -> ThreadingHTTPServer:
    if isinstance(session, WorkbenchManager):
        mgr = session
    else:
        mgr = WorkbenchManager(session, read_only=read_only, ledger=ledger)
    srv = WorkbenchServer((host, port), make_handler(mgr))
    srv.workbench_mgr = mgr
    srv.bound_host = host  # type: ignore[attr-defined]
    return srv
