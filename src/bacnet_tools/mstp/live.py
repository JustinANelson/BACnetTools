"""Live traffic sessions: a thread feeding frames from a serial port (or a pcap replay) into a TrafficLog.

I/O adapter. This module and `capture` are the only places allowed to read a clock.
The pure TrafficLog is guarded by one lock; readers use `snapshot()` / `entries_since()`.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import replace

from .analysis import AnalysisConfig, analyze
from .. import bacnet
from ..decode import PROPERTIES
from ..device import (
    BINARY_TYPES,
    OBJ_DEVICE,
    OBJ_MULTI_STATE_VALUE,
    OBJECT_TYPE_NAMES,
    PROP_ACTIVE_TEXT,
    PROP_DESCRIPTION,
    PROP_EVENT_STATE,
    PROP_INACTIVE_TEXT,
    PROP_MODEL_NAME,
    PROP_OBJECT_IDENTIFIER,
    PROP_OBJECT_LIST,
    PROP_OBJECT_NAME,
    PROP_OUT_OF_SERVICE,
    PROP_PRESENT_VALUE,
    PROP_PRIORITY_ARRAY,
    PROP_RELIABILITY,
    PROP_RELINQUISH_DEFAULT,
    PROP_STATE_TEXT,
    PROP_STATUS_FLAGS,
    PROP_UNITS,
    PROP_VENDOR_NAME,
    BacnetPoint,
    VirtualDevice,
)
from .framer import StreamFramer
from .frames import MstpFrame, decode_frame
from .monitor import TrafficLog
from .mstp_node import MstpMasterNode, MstpNodeConfig
from ..pcapio import encode_pcap, read_capture

EXPORT_FRAMES = 100_000  # raw frames kept for pcap export / --record


class DeviceController:
    """Thread-safe adapter around MstpMasterNode for UI/CLI interaction."""

    def __init__(self, node: MstpMasterNode):
        self.node = node
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)

    def status(self) -> dict:
        with self._lock:
            return self.node.status()

    def set_point(
        self,
        obj_type: int,
        instance: int,
        value: float | int | bool | None = None,
        *,
        out_of_service: bool | None = None,
    ) -> dict:
        with self._lock:
            return self.node.device.set_point(obj_type, instance, value, out_of_service=out_of_service).to_dict()

    def add_point(self, pt: BacnetPoint) -> dict:
        with self._lock:
            self.node.device.add_point(pt)
            return pt.to_dict()

    def send_who_is(self, low: int | None = None, high: int | None = None) -> None:
        with self._lock:
            self.node.send_who_is(low, high)

    def send_read_property(
        self, dst: int, obj_type: int, instance: int, prop_id: int = 85, array_index: int | None = None
    ) -> int:
        with self._lock:
            return self.node.send_read_property(dst, obj_type, instance, prop_id, array_index)

    def send_write_property(
        self,
        dst: int,
        obj_type: int,
        instance: int,
        prop_id: int,
        value: float | int | bool | str,
        value_type: str | None = None,
        priority: int | None = None,
    ) -> int:
        with self._lock:
            return self.node.send_write_property(dst, obj_type, instance, prop_id, value, value_type, priority)

    def on_frame(self, frame: MstpFrame, now_ns: int) -> list[bytes]:
        with self._cond:
            out = self.node.on_frame(frame, now_ns)
            self._cond.notify_all()
            return out

    def wait_response(self, invoke_id: int, timeout: float = 3.0) -> dict:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for resp in reversed(self.node.responses):
                    if resp.get("invoke_id") == invoke_id:
                        return dict(resp)
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"no MS/TP response for invoke_id={invoke_id} within {timeout}s")
                self._cond.wait(timeout=min(0.1, rem))

    def discover_devices(self, timeout: float = 1.5, vendor_names: dict[int, str] | None = None) -> list[dict]:
        vendors = {**bacnet.VENDOR_NAMES, **(vendor_names or {})}
        with self._cond:
            self.node.send_who_is()
        time.sleep(max(0.05, timeout))
        with self._lock:
            devs = []
            for d in self.node.discovered_devices.values():
                vid = d.get("vendor_id")
                devs.append({
                    "mac": d.get("mac"),
                    "ip": str(d.get("mac")),
                    "port": 0,
                    "instance": d.get("instance"),
                    "vendor_id": vid,
                    "vendor": vendors.get(vid, f"vendor-{vid}"),
                    "snet": None,
                    "sadr": None,
                })
            return sorted(devs, key=lambda x: (x.get("mac") or 0))

    def _read_peer_sync(self, dst_mac: int, obj_type: int, instance: int, prop_id: int,
                        array_index: int | None = None, timeout: float = 3.0) -> dict:
        iid = self.send_read_property(dst_mac, obj_type, instance, prop_id, array_index)
        try:
            return self.wait_response(iid, timeout=timeout)
        except TimeoutError:
            return {"ok": False, "error": "timeout"}

    def write_peer_property(
        self,
        dst_mac: int,
        obj_type: int,
        instance: int,
        prop_id: int,
        value: float | int | bool | str,
        value_type: str | None = None,
        priority: int | None = None,
        timeout: float = 3.0,
    ) -> dict:
        iid = self.send_write_property(dst_mac, obj_type, instance, prop_id, value, value_type, priority)
        return self.wait_response(iid, timeout=timeout)

    def walk_peer(self, dst_mac: int, device_instance: int | None = None, timeout: float = 3.0) -> dict:
        if device_instance is None:
            wc = self._read_peer_sync(dst_mac, OBJ_DEVICE, 4194303, PROP_OBJECT_IDENTIFIER, timeout=timeout)
            val = wc.get("value")
            if wc.get("ok") and isinstance(val, tuple) and len(val) == 2 and val[0] == OBJ_DEVICE:
                device_instance = int(val[1])
            else:
                with self._lock:
                    for d in self.node.discovered_devices.values():
                        if d.get("mac") == dst_mac:
                            device_instance = int(d["instance"])
                            break
        if device_instance is None:
            raise TimeoutError(f"could not determine device instance for MS/TP MAC {dst_mac}")

        dev_name = self._read_peer_sync(dst_mac, OBJ_DEVICE, device_instance, PROP_OBJECT_NAME, timeout=timeout).get("value")
        vendor_name = self._read_peer_sync(dst_mac, OBJ_DEVICE, device_instance, PROP_VENDOR_NAME, timeout=timeout).get("value")
        model_name = self._read_peer_sync(dst_mac, OBJ_DEVICE, device_instance, PROP_MODEL_NAME, timeout=timeout).get("value")

        obj_ids: list[tuple[int, int]] = []
        cnt_r = self._read_peer_sync(dst_mac, OBJ_DEVICE, device_instance, PROP_OBJECT_LIST, array_index=0, timeout=timeout)
        if cnt_r.get("ok") and isinstance(cnt_r.get("value"), int):
            for idx in range(1, cnt_r["value"] + 1):
                item = self._read_peer_sync(dst_mac, OBJ_DEVICE, device_instance, PROP_OBJECT_LIST, array_index=idx, timeout=timeout)
                v = item.get("value")
                if isinstance(v, tuple) and len(v) == 2:
                    obj_ids.append((int(v[0]), int(v[1])))

        objects = []
        for ot, inst in obj_ids:
            if ot == OBJ_DEVICE and inst == device_instance:
                continue
            nr = self._read_peer_sync(dst_mac, ot, inst, PROP_OBJECT_NAME, timeout=timeout)
            vr = self._read_peer_sync(dst_mac, ot, inst, PROP_PRESENT_VALUE, timeout=timeout)
            objects.append({
                "obj_type": ot,
                "type_name": OBJECT_TYPE_NAMES.get(ot, f"object-{ot}"),
                "instance": inst,
                "name": nr.get("value") if nr.get("ok") else None,
                "present_value": vr.get("value") if vr.get("ok") else None,
                "units": None,
                "unit_name": None,
            })
        return {
            "ip": str(dst_mac),
            "port": 0,
            "mac": dst_mac,
            "instance": device_instance,
            "name": dev_name,
            "vendor_name": vendor_name,
            "model_name": model_name,
            "objects": objects,
        }

    def inspect_peer_object(self, dst_mac: int, obj_type: int, instance: int, timeout: float = 3.0) -> dict:
        prop_ids = [
            PROP_OBJECT_NAME, PROP_DESCRIPTION, PROP_PRESENT_VALUE, PROP_STATUS_FLAGS,
            PROP_EVENT_STATE, PROP_OUT_OF_SERVICE, PROP_UNITS, PROP_RELIABILITY,
            PROP_RELINQUISH_DEFAULT, PROP_PRIORITY_ARRAY,
        ]
        if obj_type in BINARY_TYPES:
            prop_ids.extend([PROP_ACTIVE_TEXT, PROP_INACTIVE_TEXT])
        elif obj_type == OBJ_MULTI_STATE_VALUE or obj_type in (13, 14):
            prop_ids.append(PROP_STATE_TEXT)

        props_raw: dict[int, object] = {}
        for pid in prop_ids:
            rp = self._read_peer_sync(dst_mac, obj_type, instance, pid, timeout=min(timeout, 1.5))
            if rp.get("ok") and "value" in rp:
                props_raw[pid] = rp["value"]

        units_id = props_raw.get(PROP_UNITS)
        unit_name = bacnet.ENGINEERING_UNITS.get(units_id) if isinstance(units_id, int) else None
        pv = props_raw.get(PROP_PRESENT_VALUE)
        display_value = f"{pv} {unit_name}" if (pv is not None and unit_name) else ("-" if pv is None else str(pv))
        if obj_type in BINARY_TYPES:
            if pv in (1, True) and props_raw.get(PROP_ACTIVE_TEXT):
                display_value = f"{props_raw[PROP_ACTIVE_TEXT]} (1)"
            elif pv in (0, False) and props_raw.get(PROP_INACTIVE_TEXT):
                display_value = f"{props_raw[PROP_INACTIVE_TEXT]} (0)"
        elif (obj_type == OBJ_MULTI_STATE_VALUE or obj_type in (13, 14)) and isinstance(props_raw.get(PROP_STATE_TEXT), list):
            st_list = props_raw[PROP_STATE_TEXT]
            if isinstance(pv, int) and 1 <= pv <= len(st_list):
                display_value = f"{st_list[pv - 1]} ({pv})"

        sf_raw = props_raw.get(PROP_STATUS_FLAGS)
        status_flags = None
        if isinstance(sf_raw, list) and len(sf_raw) >= 4:
            status_flags = {
                "in_alarm": bool(sf_raw[0]), "fault": bool(sf_raw[1]),
                "overridden": bool(sf_raw[2]), "out_of_service": bool(sf_raw[3]),
            }
        pa_raw = props_raw.get(PROP_PRIORITY_ARRAY)
        priority_array = None
        active_priority = None
        if isinstance(pa_raw, list):
            priority_array = (pa_raw + [None] * 16)[:16]
            for i, v in enumerate(priority_array, start=1):
                if v is not None:
                    active_priority = i
                    break

        return {
            "ip": str(dst_mac),
            "port": 0,
            "mac": dst_mac,
            "obj_type": obj_type,
            "type_name": OBJECT_TYPE_NAMES.get(obj_type, f"object-{obj_type}"),
            "instance": instance,
            "name": props_raw.get(PROP_OBJECT_NAME),
            "description": props_raw.get(PROP_DESCRIPTION),
            "present_value": pv,
            "display_value": display_value,
            "units": units_id,
            "unit_name": unit_name,
            "out_of_service": props_raw.get(PROP_OUT_OF_SERVICE),
            "status_flags": status_flags,
            "relinquish_default": props_raw.get(PROP_RELINQUISH_DEFAULT),
            "priority_array": priority_array,
            "active_priority": active_priority,
            "properties": [{"id": pid, "name": PROPERTIES.get(pid, f"property-{pid}"), "value": val}
                           for pid, val in sorted(props_raw.items())],
        }

    def tick(self, now_ns: int) -> list[bytes]:
        with self._lock:
            return self.node.tick(now_ns)


class LiveSession:
    protocol = "mstp"

    def __init__(self, source_desc: str, baud: int = 38400, vendor_names: dict[int, str] | None = None,
                 record_all: bool = False, device: DeviceController | None = None):
        self.source = source_desc
        self.device = device
        self.log = TrafficLog(baud=baud, vendor_names=vendor_names)
        self._lock = threading.Lock()
        self._raw: deque[MstpFrame] = deque() if record_all else deque(maxlen=EXPORT_FRAMES)
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.error: str | None = None
        self.finished = False
        self.noise_bytes = 0
        self.aborted_frames = 0
        self._listeners: list = []

    def subscribe(self, fn) -> None:
        """Call fn(entry) for every new frame (called under the session lock; keep it fast)."""
        self._listeners.append(fn)

    def ingest(self, frames: list[MstpFrame]) -> None:
        with self._lock:
            for f in frames:
                self._raw.append(f)
                entry = self.log.add(f)
                for fn in self._listeners:
                    fn(entry)

    def entries_since(self, seq: int, limit: int = 2000) -> tuple[list[dict], int]:
        with self._lock:
            return self.log.since(seq, limit)

    def snapshot(self) -> dict:
        with self._lock:
            snap = self.log.snapshot()
        snap.update(source=self.source, error=self.error, finished=self.finished,
                    noise_bytes=self.noise_bytes, aborted_frames=self.aborted_frames)
        if self.device is not None:
            snap["device"] = self.device.status()
        return snap

    def analyze_buffered(self) -> dict:
        with self._lock:
            frames = list(self._raw)
            baud = self.log.baud
            vendors = dict(self.log.vendor_names)
        if not frames:
            return {"error": "no frames captured yet"}
        return analyze(frames, AnalysisConfig(baud=baud, vendor_names=vendors), label=self.source)

    def export_pcap(self) -> bytes:
        with self._lock:
            return encode_pcap(list(self._raw))

    def start(self, target) -> None:
        def run():
            try:
                target(self)
            except Exception as exc:  # surfaced to the UI instead of dying silently
                self.error = f"{type(exc).__name__}: {exc}"
            finally:
                self.finished = True

        self.thread = threading.Thread(target=run, name="mstp-source", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)


def open_serial(port: str, baud: int):
    """Open the adapter (8N1) in the caller's thread so errors surface immediately."""
    from .serial_io import list_serial_ports, open_serial_port

    try:
        return open_serial_port(port, baud, timeout=0.005)
    except OSError as exc:  # pragma: no cover - needs hardware
        found = ", ".join(f"{p['device']} ({p['description']})" for p in list_serial_ports()) or "none"
        text = str(exc)
        if "PermissionError" in text or "Access is denied" in text or "busy" in text.lower() or "WinError 5" in text:
            why = "it is already open in another program (Wireshark, a terminal, another bacnet_tools process)"
        elif "FileNotFoundError" in text or "No such file" in text or "WinError 2" in text:
            why = "that port does not exist - is the adapter plugged in?"
        else:
            why = text
        raise ValueError(f"cannot open {port}: {why}. Serial ports found: {found}") from exc


def serial_source(ser):
    """Return a thread target that reads `ser` until the session is stopped."""

    def run(session: LiveSession) -> None:
        framer = StreamFramer()
        offset_ns = time.time_ns() - time.monotonic_ns()
        with ser:
            while not session.stop_event.is_set():
                chunk = ser.read(ser.in_waiting or 1)
                now = time.monotonic_ns() + offset_ns
                frames = framer.feed(now, chunk) if chunk else framer.flush(now)
                session.noise_bytes = framer.stats.noise_bytes
                session.aborted_frames = framer.stats.aborted_frames
                if frames:
                    session.ingest(frames)

    return run


def replay_source(path: str, speed: float = 1.0, loop: bool = False):
    """Thread target replaying a pcap/pcapng at `speed`x (0 = as fast as possible)."""
    frames = read_capture(path).frames
    if not frames:
        raise ValueError(f"{path}: no MS/TP frames to replay")
    span_ns = frames[-1].ts_ns - frames[0].ts_ns + 1_000_000

    def run(session: LiveSession) -> None:
        lap = 0
        while True:
            t0_cap, t0_wall = frames[0].ts_ns, time.monotonic()
            batch: list[MstpFrame] = []
            for f in frames:
                if session.stop_event.is_set():
                    return
                if speed > 0:
                    wait = t0_wall + (f.ts_ns - t0_cap) / 1e9 / speed - time.monotonic()
                    if wait > 0.02 and batch:
                        session.ingest(batch)
                        batch = []
                    if wait > 0:
                        session.stop_event.wait(min(wait, 0.5))
                # later laps are shifted forward so capture time keeps increasing
                batch.append(replace(f, ts_ns=f.ts_ns + lap * span_ns) if lap else f)
                if len(batch) >= 500:
                    session.ingest(batch)
                    batch = []
            if batch:
                session.ingest(batch)
            if not loop:
                return
            lap += 1

    return run


def serial_device_source(ser, device: DeviceController, echo: bool = False):
    """Thread target that runs an active MS/TP Master Node over a serial port."""

    def run(session: LiveSession) -> None:
        framer = StreamFramer()
        offset_ns = time.time_ns() - time.monotonic_ns()
        recent_tx: deque[bytes] = deque(maxlen=16)

        def send_frames(raw_list: list[bytes], now_ns: int) -> None:
            for raw in raw_list:
                ser.write(raw)
                ser.flush()
                if echo:
                    recent_tx.append(raw)
                tx_frame = decode_frame(raw, now_ns)
                if tx_frame is not None:
                    session.ingest([tx_frame])

        with ser:
            while not session.stop_event.is_set():
                chunk = ser.read(ser.in_waiting or 1)
                now = time.monotonic_ns() + offset_ns
                frames = framer.feed(now, chunk) if chunk else framer.flush(now)
                session.noise_bytes = framer.stats.noise_bytes
                session.aborted_frames = framer.stats.aborted_frames
                for f in frames:
                    if echo and f.raw and f.raw in recent_tx:
                        recent_tx.remove(f.raw)
                        continue
                    session.ingest([f])
                    send_frames(device.on_frame(f, now), now)
                send_frames(device.tick(now), now)

    return run


def default_virtual_peers() -> list[MstpMasterNode]:
    """Two virtual MS/TP peer devices (Siemens VAV + Trane Controller) for hardware-free testing."""
    p1_dev = VirtualDevice(
        instance=1010,
        name="VAV-10",
        vendor_id=7,
        vendor_name="Siemens",
        model_name="DXR2.M12P",
        points={
            (0, 1): BacnetPoint(0, 1, "Room_Temp", 71.8, units=64, writable=False),
            (2, 1): BacnetPoint(2, 1, "Cooling_Setpoint", 72.0, units=64, writable=True),
        },
    )
    p2_dev = VirtualDevice(
        instance=1020,
        name="AHU-20",
        vendor_id=2,
        vendor_name="Trane",
        model_name="UC600",
        points={
            (0, 1): BacnetPoint(0, 1, "Discharge_Air_Temp", 54.5, units=64, writable=False),
            (1, 1): BacnetPoint(1, 1, "Supply_Fan_Speed", 65.0, units=98, writable=True),
        },
    )
    return [
        MstpMasterNode(MstpNodeConfig(ts=10, max_master=127, npoll=50), p1_dev),
        MstpMasterNode(MstpNodeConfig(ts=20, max_master=127, npoll=50), p2_dev),
    ]


def virtual_bus_source(device: DeviceController, peers: list[MstpMasterNode] | None = None, tick_s: float = 0.005):
    """Thread target running our MS/TP node on an in-memory RS-485 bus with virtual peers."""
    bus_peers = list(peers) if peers is not None else default_virtual_peers()

    def run(session: LiveSession) -> None:
        offset_ns = time.time_ns() - time.monotonic_ns()
        wire_q: deque[tuple[str, bytes]] = deque()
        # Seed initial timestamps
        now0 = time.monotonic_ns() + offset_ns
        for p in bus_peers:
            p.last_bus_activity_ns = now0
            p.state_entered_ns = now0
        with device._lock:
            device.node.last_bus_activity_ns = now0
            device.node.state_entered_ns = now0

        def deliver(sender_id: str, raw: bytes, now_ns: int) -> None:
            f = decode_frame(raw, now_ns)
            if f is None:
                return
            session.ingest([f])
            if sender_id != "local":
                for tx in device.on_frame(f, now_ns):
                    wire_q.append(("local", tx))
            for idx, p in enumerate(bus_peers):
                pid = f"peer-{idx}"
                if sender_id != pid:
                    for tx in p.on_frame(f, now_ns):
                        wire_q.append((pid, tx))

        while not session.stop_event.is_set():
            now = time.monotonic_ns() + offset_ns
            for tx in device.tick(now):
                wire_q.append(("local", tx))
            for idx, p in enumerate(bus_peers):
                for tx in p.tick(now):
                    wire_q.append((f"peer-{idx}", tx))
            steps = 0
            while wire_q and steps < 64:
                sender_id, raw = wire_q.popleft()
                deliver(sender_id, raw, now)
                steps += 1
            session.stop_event.wait(tick_s)

    return run
