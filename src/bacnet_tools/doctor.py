"""Environment & non-admin preflight check (I/O adapter, stdlib only)."""

from __future__ import annotations

import ctypes
import ipaddress
import os
import platform
import re
import site
import socket
import subprocess
import sys

from .mstp.serial_io import has_pyserial, list_serial_ports


def _is_admin() -> bool:
    if sys.platform == "win32":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid and geteuid() == 0)


def _local_ipv4s() -> list[str]:
    ips: set[str] = set()
    try:
        _, _, addrs = socket.gethostbyname_ex(socket.gethostname())
        for a in addrs:
            if not a.startswith("127."):
                ips.add(a)
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ips)


def list_network_interfaces() -> list[dict]:
    """Return active IPv4 network interfaces with subnet mask, broadcast, and gateway."""
    if sys.platform == "win32":
        try:
            proc = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=3)
            if proc.returncode == 0 and proc.stdout:
                out: list[dict] = []
                cur_adapter = ""
                cur_ip = cur_mask = cur_gw = ""

                def flush() -> None:
                    if not cur_ip:
                        return
                    try:
                        iface = ipaddress.IPv4Interface(f"{cur_ip}/{cur_mask or '255.255.255.0'}")
                        prefix = iface.network.prefixlen
                        bcast = str(iface.network.broadcast_address)
                    except ValueError:
                        prefix = None
                        bcast = "255.255.255.255"
                    out.append({
                        "adapter": cur_adapter or "Adapter",
                        "ip": cur_ip,
                        "mask": cur_mask,
                        "prefixlen": prefix,
                        "cidr": f"{cur_ip}/{prefix}" if prefix is not None else cur_ip,
                        "broadcast": bcast,
                        "gateway": cur_gw,
                        "apipa": cur_ip.startswith("169.254."),
                    })

                for raw_line in proc.stdout.splitlines():
                    line = raw_line.rstrip()
                    if not line:
                        continue
                    if not line[0].isspace() and line.endswith(":"):
                        flush()
                        cur_adapter = line[:-1].strip()
                        for pfx in ("Ethernet adapter ", "Wireless LAN adapter ", "Unknown adapter "):
                            if cur_adapter.startswith(pfx):
                                cur_adapter = cur_adapter[len(pfx):]
                        cur_ip = cur_mask = cur_gw = ""
                        continue
                    low = line.lower()
                    if "ipv4 address" in low and ":" in line:
                        val = line.split(":", 1)[1].strip()
                        m = re.match(r"(\d+\.\d+\.\d+\.\d+)", val)
                        if m:
                            if cur_ip:
                                flush()
                                cur_mask = cur_gw = ""
                            cur_ip = m.group(1)
                    elif "subnet mask" in low and ":" in line:
                        val = line.split(":", 1)[1].strip()
                        m = re.match(r"(\d+\.\d+\.\d+\.\d+)", val)
                        if m:
                            cur_mask = m.group(1)
                    elif "default gateway" in low and ":" in line:
                        val = line.split(":", 1)[1].strip()
                        m = re.match(r"(\d+\.\d+\.\d+\.\d+)", val)
                        if m:
                            cur_gw = m.group(1)
                flush()
                if out:
                    return out
        except (OSError, subprocess.SubprocessError):
            pass

    return [
        {
            "adapter": "NIC",
            "ip": ip,
            "mask": "",
            "prefixlen": None,
            "cidr": ip,
            "broadcast": "255.255.255.255",
            "gateway": "",
            "apipa": ip.startswith("169.254."),
        }
        for ip in _local_ipv4s()
    ]


def _check_udp_bind(host: str, port: int) -> tuple[bool, str | None]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return True, None
    except OSError as exc:
        return False, str(exc)
    finally:
        sock.close()


def _check_tcp_loopback() -> tuple[bool, str | None]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return True, None
    except OSError as exc:
        return False, str(exc)
    finally:
        sock.close()


def run_doctor() -> dict:
    is_admin = _is_admin()
    ports = list_serial_ports()
    pyser = has_pyserial()
    serial_backend = "pyserial" if pyser else ("win32-ctypes" if sys.platform == "win32" else "none")
    ips = _local_ipv4s()
    udp_ok, udp_err = _check_udp_bind("0.0.0.0", 47808)
    http_ok, http_err = _check_tcp_loopback()

    recs: list[str] = []
    if not is_admin:
        recs.append(
            "Running as standard user (non-admin): BACnet/IP UDP client/monitor/device, "
            "offline PCAP analysis, Win32 COM port serial, and 127.0.0.1 Web UI all work without admin."
        )
        recs.append(
            "Raw packet sniffing (Npcap/Wireshark) requires admin; for BACnet/IP without admin use "
            "`bacnet-tools ip monitor` (UDP) or analyze captures exported from a router/SPAN port."
        )
    if not pyser and sys.platform == "win32":
        recs.append("pyserial is not installed; using built-in Win32 ctypes COM port backend (zero dependencies).")
    elif not pyser:
        recs.append("pyserial is not installed; install with `pip install --user pyserial` for MS/TP serial.")
    if not ports:
        recs.append("No serial/COM ports currently detected. Plug in an inbox-driver USB-RS485 adapter (FTDI/CP210x).")
    if not udp_ok:
        recs.append(
            f"UDP port 47808 bind check failed ({udp_err}). Another BACnet app may be running; "
            "use `--port 47809` or `--bbmd IP:47808` Foreign Device mode."
        )
    if not ips:
        recs.append("No non-loopback IPv4 address detected; check NIC/Ethernet connection for live BACnet/IP.")

    return {
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "user_site": site.getusersitepackages(),
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "is_admin": is_admin,
        },
        "serial": {
            "backend": serial_backend,
            "pyserial_installed": pyser,
            "ports": ports,
        },
        "network": {
            "hostname": socket.gethostname(),
            "ipv4_addresses": ips,
            "interfaces": list_network_interfaces(),
            "udp_47808_bindable": udp_ok,
            "udp_47808_error": udp_err,
            "http_loopback_ok": http_ok,
            "http_loopback_error": http_err,
        },
        "recommendations": recs,
    }


def render_doctor_text(info: dict) -> str:
    py = info["python"]
    pl = info["platform"]
    sr = info["serial"]
    nw = info["network"]
    lines = [
        "=== BACnetTools System & Non-Admin Doctor ===",
        f"OS: {pl['system']} {pl['release']}  |  Admin privileges: {'YES' if pl['is_admin'] else 'NO (standard user)'}",
        f"Python: {py['version']} ({py['executable']})",
        f"Serial backend: {sr['backend']}  |  COM/Serial ports: {len(sr['ports'])}",
    ]
    for p in sr["ports"]:
        lines.append(f"  - {p['device']}  {p['description']}")
    lines.append(f"Host: {nw['hostname']}  |  IPv4: {', '.join(nw['ipv4_addresses']) or '(none)'}")
    lines.append(f"UDP 47808 bindable: {'YES' if nw['udp_47808_bindable'] else 'NO (' + str(nw['udp_47808_error']) + ')'}")
    lines.append(f"HTTP 127.0.0.1 loopback: {'YES' if nw['http_loopback_ok'] else 'NO (' + str(nw['http_loopback_error']) + ')'}")
    if info["recommendations"]:
        lines.append("\n--- recommendations ---")
        for r in info["recommendations"]:
            lines.append(f"  * {r}")
    return "\n".join(lines) + "\n"
