"""I/O adapters for Siemens APOGEE P1 (RS-485 serial) and P2 (PCAP/TCP scan)."""

from __future__ import annotations

import ipaddress
import json
import socket
import struct
import time
from pathlib import Path

from ..mstp.serial_io import open_serial_port
from ..pcapio import IP_LINKTYPES, CaptureError, _extract_ipv4, _iter_pcap, _iter_pcapng
from .p1 import DEFAULT_P1_BAUD, P1Burst, P1GapFramer
from .p2 import P2_TCP_PORTS, P2_UDP_PORTS, P2Packet


def parse_p2_pcap_bytes(data: bytes) -> list[P2Packet]:
    """Extract TCP/UDP packets on known Siemens APOGEE P2 ports from pcap/pcapng."""
    records = _iter_pcapng(data) if data[:4] == b"\x0a\x0d\x0d\x0a" else _iter_pcap(data)
    out: list[P2Packet] = []
    for ts_ns, linktype, raw in records:
        if linktype not in IP_LINKTYPES:
            continue
        ip = _extract_ipv4(linktype, raw)
        if ip is None or len(ip) < 20 or (ip[0] >> 4) != 4:
            continue
        ihl = (ip[0] & 0x0F) * 4
        total_len = min(len(ip), struct.unpack_from(">H", ip, 2)[0])
        if ihl < 20 or total_len < ihl + 8:
            continue
        proto_num = ip[9]
        src_ip = f"{ip[12]}.{ip[13]}.{ip[14]}.{ip[15]}"
        dst_ip = f"{ip[16]}.{ip[17]}.{ip[18]}.{ip[19]}"
        body = ip[ihl:total_len]

        if proto_num == 6 and len(body) >= 20:  # TCP
            sport, dport = struct.unpack_from(">HH", body, 0)
            if sport not in P2_TCP_PORTS and dport not in P2_TCP_PORTS:
                continue
            doff = ((body[12] >> 4) & 0x0F) * 4
            flags = body[13]
            payload = body[doff:] if doff >= 20 and doff <= len(body) else b""
            out.append(P2Packet(ts_ns, "tcp", src_ip, sport, dst_ip, dport, flags, payload))
        elif proto_num == 17 and len(body) >= 8:  # UDP
            sport, dport, ulen = struct.unpack_from(">HHH", body, 0)
            if sport not in P2_UDP_PORTS and dport not in P2_UDP_PORTS:
                continue
            payload = body[8 : min(len(body), ulen)]
            out.append(P2Packet(ts_ns, "udp", src_ip, sport, dst_ip, dport, 0, payload))
    return out


def read_p2_pcap(path: str | Path) -> list[P2Packet]:
    p = Path(path)
    if not p.exists():
        raise CaptureError(f"capture file not found: {path}")
    return parse_p2_pcap_bytes(p.read_bytes())


def save_p1_jsonl(path: str | Path, bursts: list[P1Burst]) -> None:
    lines = [
        json.dumps({"ts_ns": b.ts_ns, "gap_before_ms": b.gap_before_ms, "hex": b.raw.hex()})
        for b in bursts
    ]
    Path(path).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def load_p1_jsonl(path: str | Path) -> list[P1Burst]:
    out: list[P1Burst] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        out.append(P1Burst(int(obj["ts_ns"]), bytes.fromhex(obj["hex"]), float(obj.get("gap_before_ms", 0.0))))
    return out


def capture_p1_serial(
    port: str,
    baud: int = DEFAULT_P1_BAUD,
    duration_s: float | None = 15.0,
    gap_ms: float = 12.0,
    out_jsonl: str | Path | None = None,
) -> list[P1Burst]:
    framer = P1GapFramer(gap_ms=gap_ms)
    bursts: list[P1Burst] = []
    start = time.monotonic()
    offset_ns = time.time_ns() - time.monotonic_ns()
    with open_serial_port(port, baud=baud, timeout=0.005) as ser:
        try:
            while duration_s is None or (time.monotonic() - start) < duration_s:
                waiting = getattr(ser, "in_waiting", 0) or 1
                chunk = ser.read(waiting)
                now = time.monotonic_ns() + offset_ns
                if chunk:
                    bursts.extend(framer.feed(now, chunk))
                else:
                    bursts.extend(framer.flush(now))
        except KeyboardInterrupt:
            pass
    bursts.extend(framer.drain())
    if out_jsonl:
        save_p1_jsonl(out_jsonl, bursts)
    return bursts


def _expand_targets(targets: list[str]) -> list[str]:
    ips: list[str] = []
    for t in targets:
        if "/" in t:
            net = ipaddress.ip_network(t, strict=False)
            for host in net.hosts():
                ips.append(str(host))
        else:
            ips.append(t)
    return ips


def scan_p2_hosts(
    targets: list[str],
    ports: tuple[int, ...] = tuple(P2_TCP_PORTS.keys()),
    timeout: float = 0.5,
) -> list[dict]:
    """Probe target IPs/CIDRs for open Siemens APOGEE P2 TCP ports (non-admin)."""
    results: list[dict] = []
    for ip in _expand_targets(targets):
        open_ports: list[dict] = []
        for port in ports:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            try:
                if sock.connect_ex((ip, port)) == 0:
                    open_ports.append({"port": port, "service": P2_TCP_PORTS.get(port, f"TCP/{port}")})
            except OSError:
                pass
            finally:
                sock.close()
        if open_ports:
            results.append({"ip": ip, "open_ports": open_ports})
    return results
