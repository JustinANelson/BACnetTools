"""Live BACnet/IP sessions: UDP listener, pcap replay, active UDP device, and virtual LAN.

I/O adapter: reads wall/monotonic clocks and opens UDP sockets.
"""

from __future__ import annotations

import socket
import threading
import time
from collections import deque

from .. import bacnet
from ..device import (
    OBJ_ANALOG_INPUT,
    OBJ_ANALOG_VALUE,
    OBJ_BINARY_VALUE,
    PROP_PRESENT_VALUE,
    BacnetPoint,
    VirtualDevice,
    build_read_property,
    build_who_is,
    build_write_property,
    decode_client_response,
)
from ..pcapio import encode_bip_pcap, read_capture
from .analysis import BipAnalysisConfig, analyze_bip
from .bvlc import (
    DEFAULT_BIP_PORT,
    ORIGINAL_BROADCAST_NPDU,
    BipPacket,
    decode_bvlc,
    encode_broadcast_npdu,
    encode_unicast_npdu,
)
from .foreign import ForeignDeviceRegistration
from .monitor import BipTrafficLog

EXPORT_PACKETS = 100_000


class BipDeviceController:
    """Thread-safe BACnet/IP adapter around VirtualDevice for UI/CLI interaction."""

    def __init__(self, device: VirtualDevice, local_ip: str = "127.0.0.1", local_port: int = DEFAULT_BIP_PORT):
        self.device = device
        self.local_ip = local_ip
        self.local_port = local_port
        self._lock = threading.Lock()
        self._tx_queue: deque[tuple[str, int, bytes]] = deque()
        self._invoke_id = 1
        self.responses: deque[dict] = deque(maxlen=50)

    def status(self) -> dict:
        with self._lock:
            return {
                "protocol": "bacnet-ip",
                "mac": f"{self.local_ip}:{self.local_port}",
                "instance": self.device.instance,
                "name": self.device.name,
                "points": self.device.points_list(),
                "responses": list(self.responses),
            }

    def set_point(
        self,
        obj_type: int,
        instance: int,
        value: float | int | bool | None = None,
        *,
        out_of_service: bool | None = None,
    ) -> dict:
        with self._lock:
            return self.device.set_point(obj_type, instance, value, out_of_service=out_of_service).to_dict()

    def add_point(self, pt: BacnetPoint) -> dict:
        with self._lock:
            self.device.add_point(pt)
            return pt.to_dict()

    def send_who_is(self, low: int | None = None, high: int | None = None,
                    broadcast_ip: str = "255.255.255.255", port: int = DEFAULT_BIP_PORT) -> None:
        with self._lock:
            self._tx_queue.append((broadcast_ip, port, encode_broadcast_npdu(build_who_is(low, high))))

    def send_read_property(
        self,
        dst: str,
        obj_type: int,
        instance: int,
        prop_id: int = PROP_PRESENT_VALUE,
    ) -> int:
        ip, port = _parse_addr(dst, self.local_port)
        with self._lock:
            iid = self._invoke_id
            self._invoke_id = (self._invoke_id % 254) + 1
            raw = encode_unicast_npdu(build_read_property(iid, obj_type, instance, prop_id))
            self._tx_queue.append((ip, port, raw))
            return iid

    def send_write_property(
        self,
        dst: str,
        obj_type: int,
        instance: int,
        prop_id: int,
        value: float | int | bool | str,
        value_type: str | None = None,
        priority: int | None = None,
    ) -> int:
        ip, port = _parse_addr(dst, self.local_port)
        with self._lock:
            iid = self._invoke_id
            self._invoke_id = (self._invoke_id % 254) + 1
            raw = encode_unicast_npdu(
                build_write_property(iid, obj_type, instance, prop_id, value, value_type, priority)
            )
            self._tx_queue.append((ip, port, raw))
            return iid

    def pop_tx(self) -> list[tuple[str, int, bytes]]:
        with self._lock:
            out = list(self._tx_queue)
            self._tx_queue.clear()
            return out

    def handle_incoming(self, pkt: BipPacket, broadcast_ip: str = "255.255.255.255") -> tuple[str, int, bytes] | None:
        if not pkt.bvlc_ok or not pkt.npdu:
            return None
        npdu = bacnet.parse_npdu(pkt.npdu)
        if npdu is None or npdu.network_message is not None:
            return None
        apdu = bacnet.parse_apdu(npdu.payload)
        if apdu is None:
            return None
        with self._lock:
            if apdu.pdu_type in bacnet.RESPONSE_PDUS:
                resp = decode_client_response(apdu, pkt.effective_src)
                if resp is not None:
                    self.responses.appendleft(resp)
                return None
            res = self.device.handle_npdu(pkt.npdu, src_addr=0)
            if res is None:
                return None
            is_bcast, reply_npdu = res
            if is_bcast:
                return (broadcast_ip, self.local_port, encode_broadcast_npdu(reply_npdu))
            return (pkt.src_ip, pkt.src_port, encode_unicast_npdu(reply_npdu))


def _parse_addr(dst: str | int, default_port: int) -> tuple[str, int]:
    s = str(dst).strip()
    if ":" in s:
        ip, p = s.rsplit(":", 1)
        return ip, int(p)
    return s, default_port


class BipLiveSession:
    protocol = "bacnet-ip"

    def __init__(
        self,
        source_desc: str,
        vendor_names: dict[int, str] | None = None,
        record_all: bool = False,
        device: BipDeviceController | None = None,
    ):
        self.source = source_desc
        self.device = device
        self.log = BipTrafficLog(vendor_names=vendor_names)
        self._lock = threading.Lock()
        self._raw: deque[BipPacket] = deque() if record_all else deque(maxlen=EXPORT_PACKETS)
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.error: str | None = None
        self.finished = False
        self._listeners: list = []

    def subscribe(self, fn) -> None:
        self._listeners.append(fn)

    def ingest(self, packets: list[BipPacket]) -> None:
        with self._lock:
            for p in packets:
                self._raw.append(p)
                entry = self.log.add(p)
                for fn in self._listeners:
                    fn(entry)

    def entries_since(self, seq: int, limit: int = 2000) -> tuple[list[dict], int]:
        with self._lock:
            return self.log.since(seq, limit)

    def snapshot(self) -> dict:
        with self._lock:
            snap = self.log.snapshot()
        snap.update(source=self.source, error=self.error, finished=self.finished,
                    noise_bytes=0, aborted_frames=0)
        if self.device is not None:
            snap["device"] = self.device.status()
        return snap

    def analyze_buffered(self) -> dict:
        with self._lock:
            pkts = list(self._raw)
            vendors = dict(self.log.vendor_names)
        if not pkts:
            return {"error": "no packets captured yet"}
        return analyze_bip(pkts, BipAnalysisConfig(vendor_names=vendors), label=self.source)

    def export_pcap(self) -> bytes:
        with self._lock:
            return encode_bip_pcap(list(self._raw))

    def start(self, target) -> None:
        def run() -> None:
            try:
                target(self)
            except Exception as exc:
                self.error = str(exc)
            finally:
                self.finished = True

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2.0)


def udp_source(bind_ip: str = "0.0.0.0", port: int = DEFAULT_BIP_PORT, bbmd: tuple[str, int] | None = None):
    """Listen for BACnet/IP traffic; with `bbmd`, stay registered there to receive its forwarded broadcasts."""

    def run(session: BipLiveSession) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((bind_ip, port))
        sock.settimeout(0.2)
        try:
            reg = ForeignDeviceRegistration((socket.gethostbyname(bbmd[0]), bbmd[1])) if bbmd else None
            while not session.stop_event.is_set():
                if reg is not None:
                    renewal = reg.poll(time.monotonic())
                    session.error = reg.problem
                    if renewal:
                        try:
                            sock.sendto(renewal, reg.bbmd)
                        except OSError as exc:  # e.g. network down for a moment: keep listening and retry
                            session.error = f"cannot reach BBMD {reg.bbmd[0]}:{reg.bbmd[1]}: {exc}"
                try:
                    data, (src_ip, src_port) = sock.recvfrom(4096)
                except (TimeoutError, ConnectionResetError):  # Windows reports an unreachable BBMD as a reset
                    continue
                pkt = decode_bvlc(data, ts_ns=time.time_ns(), src_ip=src_ip, src_port=src_port,
                                  dst_ip=bind_ip, dst_port=port)
                if pkt is not None and reg is not None:
                    reg.on_packet(pkt, time.monotonic())
                if pkt is not None:
                    session.ingest([pkt])
        finally:
            sock.close()

    return run


def bip_replay_source(path: str, speed: float = 1.0, loop: bool = False):
    packets = read_capture(path, proto="ip").packets

    def run(session: BipLiveSession) -> None:
        if not packets:
            return
        while not session.stop_event.is_set():
            prev_ts = packets[0].ts_ns
            for p in packets:
                if session.stop_event.is_set():
                    return
                if speed > 0:
                    dt = (p.ts_ns - prev_ts) / 1e9 / speed
                    if dt > 0:
                        session.stop_event.wait(min(dt, 1.0))
                prev_ts = p.ts_ns
                session.ingest([p])
            if not loop:
                break

    return run


def udp_device_source(
    bind_ip: str,
    port: int,
    ctrl: BipDeviceController,
    broadcast_ip: str = "255.255.255.255",
):
    def run(session: BipLiveSession) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((bind_ip, port))
        actual_port = sock.getsockname()[1]
        ctrl.local_port = actual_port
        sock.settimeout(0.05)
        try:
            # Announce I-Am on startup
            iam_raw = encode_broadcast_npdu(
                bacnet.encode_i_am(ctrl.device.instance, ctrl.device.vendor_id, ctrl.device.max_apdu)
            )
            try:
                sock.sendto(iam_raw, (broadcast_ip, actual_port))
            except OSError:
                pass
            pkt_iam = decode_bvlc(iam_raw, ts_ns=time.time_ns(), src_ip=ctrl.local_ip, src_port=actual_port,
                                  dst_ip=broadcast_ip, dst_port=actual_port)
            if pkt_iam:
                session.ingest([pkt_iam])

            while not session.stop_event.is_set():
                for tx_ip, tx_port, tx_raw in ctrl.pop_tx():
                    sock.sendto(tx_raw, (tx_ip, tx_port))
                    tx_pkt = decode_bvlc(tx_raw, ts_ns=time.time_ns(), src_ip=ctrl.local_ip, src_port=actual_port,
                                         dst_ip=tx_ip, dst_port=tx_port)
                    if tx_pkt:
                        session.ingest([tx_pkt])

                try:
                    data, (src_ip, src_port) = sock.recvfrom(4096)
                except TimeoutError:
                    continue

                pkt = decode_bvlc(data, ts_ns=time.time_ns(), src_ip=src_ip, src_port=src_port,
                                  dst_ip=ctrl.local_ip, dst_port=actual_port)
                if pkt is None:
                    continue
                session.ingest([pkt])
                reply = ctrl.handle_incoming(pkt, broadcast_ip=broadcast_ip)
                if reply is not None:
                    rep_ip, rep_port, rep_raw = reply
                    sock.sendto(rep_raw, (rep_ip, rep_port))
                    if rep_port != src_port and (rep_ip == broadcast_ip):
                        sock.sendto(rep_raw, (src_ip, src_port))
                    rep_pkt = decode_bvlc(rep_raw, ts_ns=time.time_ns(), src_ip=ctrl.local_ip, src_port=actual_port,
                                          dst_ip=rep_ip, dst_port=rep_port)
                    if rep_pkt:
                        session.ingest([rep_pkt])
        finally:
            sock.close()

    return run


def virtual_lan_source(ctrl: BipDeviceController):
    """In-memory BACnet/IP LAN with two simulated peer controllers."""
    peers = {
        "10.0.0.11": VirtualDevice(
            instance=2011, name="AHU-1", vendor_id=7,
            points={
                (OBJ_ANALOG_INPUT, 1): BacnetPoint(OBJ_ANALOG_INPUT, 1, "Discharge_Temp", 55.4, units=64),
                (OBJ_ANALOG_VALUE, 1): BacnetPoint(OBJ_ANALOG_VALUE, 1, "Discharge_SP", 55.0, units=64, writable=True),
            },
        ),
        "10.0.0.12": VirtualDevice(
            instance=2012, name="VAV-101", vendor_id=2,
            points={
                (OBJ_ANALOG_INPUT, 1): BacnetPoint(OBJ_ANALOG_INPUT, 1, "Space_Temp", 72.1, units=64),
                (OBJ_BINARY_VALUE, 1): BacnetPoint(OBJ_BINARY_VALUE, 1, "Occ_Cmd", 1, writable=True),
            },
        ),
    }

    def run(session: BipLiveSession) -> None:
        # Initial I-Am announcements
        now = time.time_ns()
        init_pkts: list[BipPacket] = []
        for pip, pdev in peers.items():
            raw = encode_broadcast_npdu(bacnet.encode_i_am(pdev.instance, pdev.vendor_id, pdev.max_apdu))
            p = decode_bvlc(raw, ts_ns=now, src_ip=pip, dst_ip="10.0.0.255")
            if p:
                init_pkts.append(p)
            now += 2_000_000
        session.ingest(init_pkts)

        tick = 0
        while not session.stop_event.is_set():
            # Process any UI/CLI queued requests
            for tx_ip, tx_port, tx_raw in ctrl.pop_tx():
                now = time.time_ns()
                tx_pkt = decode_bvlc(tx_raw, ts_ns=now, src_ip=ctrl.local_ip, src_port=ctrl.local_port,
                                     dst_ip=tx_ip, dst_port=tx_port)
                if tx_pkt is None:
                    continue
                session.ingest([tx_pkt])
                targets = list(peers.items()) if tx_pkt.bvlc_function == ORIGINAL_BROADCAST_NPDU else (
                    [(tx_ip, peers[tx_ip])] if tx_ip in peers else []
                )
                for pip, pdev in targets:
                    res = pdev.handle_npdu(tx_pkt.npdu)
                    if res is not None:
                        is_bcast, rep_npdu = res
                        rep_raw = encode_broadcast_npdu(rep_npdu) if is_bcast else encode_unicast_npdu(rep_npdu)
                        rep_pkt = decode_bvlc(
                            rep_raw, ts_ns=time.time_ns(), src_ip=pip, src_port=DEFAULT_BIP_PORT,
                            dst_ip="10.0.0.255" if is_bcast else ctrl.local_ip, dst_port=ctrl.local_port,
                        )
                        if rep_pkt:
                            session.ingest([rep_pkt])
                            ctrl.handle_incoming(rep_pkt)

            # Periodic peer poll against our local VirtualDevice
            if tick % 10 == 5:
                req_raw = encode_unicast_npdu(build_read_property((tick % 200) + 1, OBJ_ANALOG_INPUT, 1))
                req_pkt = decode_bvlc(req_raw, ts_ns=time.time_ns(), src_ip="10.0.0.11",
                                      dst_ip=ctrl.local_ip, dst_port=ctrl.local_port)
                if req_pkt:
                    session.ingest([req_pkt])
                    reply = ctrl.handle_incoming(req_pkt)
                    if reply is not None:
                        rep_ip, rep_port, rep_raw = reply
                        rep_pkt = decode_bvlc(rep_raw, ts_ns=time.time_ns(), src_ip=ctrl.local_ip,
                                              src_port=ctrl.local_port, dst_ip=rep_ip, dst_port=rep_port)
                        if rep_pkt:
                            session.ingest([rep_pkt])

            tick += 1
            session.stop_event.wait(0.1)

    return run
