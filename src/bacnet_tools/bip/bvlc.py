"""BACnet/IP Virtual Link Control (BVLC, ASHRAE 135 Annex J) pure codec.

Domain module: no I/O, no sockets, no clocks, no randomness.
"""

from __future__ import annotations

from dataclasses import dataclass

BVLC_TYPE_BIP = 0x81
DEFAULT_BIP_PORT = 47808  # 0xBAC0

# BVLC function codes (Annex J.2)
BVLC_RESULT = 0x00
WRITE_BDT = 0x01
READ_BDT = 0x02
READ_BDT_ACK = 0x03
FORWARDED_NPDU = 0x04
REGISTER_FOREIGN_DEVICE = 0x05
READ_FDT = 0x06
READ_FDT_ACK = 0x07
DELETE_FDT_ENTRY = 0x08
DISTRIBUTE_BROADCAST_TO_NETWORK = 0x09
ORIGINAL_UNICAST_NPDU = 0x0A
ORIGINAL_BROADCAST_NPDU = 0x0B

BVLC_NAMES = {
    BVLC_RESULT: "BVLC-Result",
    WRITE_BDT: "Write-BDT",
    READ_BDT: "Read-BDT",
    READ_BDT_ACK: "Read-BDT-Ack",
    FORWARDED_NPDU: "Forwarded-NPDU",
    REGISTER_FOREIGN_DEVICE: "Register-Foreign-Device",
    READ_FDT: "Read-FDT",
    READ_FDT_ACK: "Read-FDT-Ack",
    DELETE_FDT_ENTRY: "Delete-FDT-Entry",
    DISTRIBUTE_BROADCAST_TO_NETWORK: "Distribute-Broadcast-To-Network",
    ORIGINAL_UNICAST_NPDU: "Original-Unicast-NPDU",
    ORIGINAL_BROADCAST_NPDU: "Original-Broadcast-NPDU",
}

BVLC_RESULT_CODES = {
    0x0000: "Successful completion",
    0x0010: "Write-Broadcast-Distribution-Table NAK",
    0x0020: "Read-Broadcast-Distribution-Table NAK",
    0x0030: "Register-Foreign-Device NAK",
    0x0040: "Read-Foreign-Device-Table NAK",
    0x0050: "Delete-Foreign-Device-Table-Entry NAK",
    0x0060: "Distribute-Broadcast-To-Network NAK",
}

BROADCAST_FUNCTIONS = frozenset({
    ORIGINAL_BROADCAST_NPDU,
    FORWARDED_NPDU,
    DISTRIBUTE_BROADCAST_TO_NETWORK,
})


def _ip_str(raw: bytes) -> str:
    return f"{raw[0]}.{raw[1]}.{raw[2]}.{raw[3]}"


def _ip_bytes(ip: str) -> bytes:
    parts = [int(p) for p in ip.split(".")]
    if len(parts) != 4 or any(not 0 <= p <= 255 for p in parts):
        raise ValueError(f"invalid IPv4 address: {ip!r}")
    return bytes(parts)


@dataclass(frozen=True)
class BipPacket:
    ts_ns: int
    src_ip: str
    src_port: int
    dst_ip: str
    dst_port: int
    bvlc_function: int
    bvlc_ok: bool
    orig_ip: str | None
    orig_port: int | None
    npdu: bytes
    raw: bytes
    bvlc_detail: dict | None = None

    @property
    def src_addr(self) -> str:
        return f"{self.src_ip}:{self.src_port}"

    @property
    def dst_addr(self) -> str:
        return f"{self.dst_ip}:{self.dst_port}"

    @property
    def orig_addr(self) -> str | None:
        return f"{self.orig_ip}:{self.orig_port}" if self.orig_ip and self.orig_port is not None else None

    @property
    def effective_src(self) -> str:
        return self.orig_addr or self.src_addr

    @property
    def effective_ip(self) -> str:
        return self.orig_ip or self.src_ip

    @property
    def is_broadcast(self) -> bool:
        return self.bvlc_function in BROADCAST_FUNCTIONS

    @property
    def function_name(self) -> str:
        return BVLC_NAMES.get(self.bvlc_function, f"BVLC-0x{self.bvlc_function:02x}")


def decode_bvlc(
    raw: bytes,
    *,
    ts_ns: int = 0,
    src_ip: str = "0.0.0.0",
    src_port: int = DEFAULT_BIP_PORT,
    dst_ip: str = "0.0.0.0",
    dst_port: int = DEFAULT_BIP_PORT,
) -> BipPacket | None:
    """Decode a BVLC datagram. Returns None only if `raw` does not start with 0x81."""
    if len(raw) < 4 or raw[0] != BVLC_TYPE_BIP:
        return None
    fn = raw[1]
    length = (raw[2] << 8) | raw[3]
    if length < 4 or length > len(raw):
        return BipPacket(ts_ns, src_ip, src_port, dst_ip, dst_port, fn, False, None, None, b"", raw)
    body = raw[4:length]
    orig_ip: str | None = None
    orig_port: int | None = None
    npdu = b""
    detail: dict | None = None
    ok = True

    if fn in (ORIGINAL_UNICAST_NPDU, ORIGINAL_BROADCAST_NPDU, DISTRIBUTE_BROADCAST_TO_NETWORK):
        npdu = body
        ok = len(npdu) >= 2
    elif fn == FORWARDED_NPDU:
        if len(body) < 8:
            ok = False
        else:
            orig_ip = _ip_str(body[0:4])
            orig_port = (body[4] << 8) | body[5]
            npdu = body[6:]
    elif fn == BVLC_RESULT:
        if len(body) != 2:
            ok = False
        else:
            code = (body[0] << 8) | body[1]
            detail = {"result_code": code, "result_name": BVLC_RESULT_CODES.get(code, f"0x{code:04x}")}
    elif fn == REGISTER_FOREIGN_DEVICE:
        if len(body) != 2:
            ok = False
        else:
            detail = {"ttl": (body[0] << 8) | body[1]}
    elif fn in (READ_BDT, READ_FDT):
        ok = len(body) == 0
    elif fn in (WRITE_BDT, READ_BDT_ACK):
        if len(body) % 10 != 0:
            ok = False
        else:
            entries = []
            for i in range(0, len(body), 10):
                entries.append({
                    "ip": _ip_str(body[i : i + 4]),
                    "port": (body[i + 4] << 8) | body[i + 5],
                    "mask": _ip_str(body[i + 6 : i + 10]),
                })
            detail = {"bdt_entries": entries}
    elif fn == READ_FDT_ACK:
        if len(body) % 10 != 0:
            ok = False
        else:
            entries = []
            for i in range(0, len(body), 10):
                entries.append({
                    "ip": _ip_str(body[i : i + 4]),
                    "port": (body[i + 4] << 8) | body[i + 5],
                    "ttl": (body[i + 6] << 8) | body[i + 7],
                    "remaining": (body[i + 8] << 8) | body[i + 9],
                })
            detail = {"fdt_entries": entries}
    elif fn == DELETE_FDT_ENTRY:
        if len(body) != 6:
            ok = False
        else:
            detail = {
                "delete_ip": _ip_str(body[0:4]),
                "delete_port": (body[4] << 8) | body[5],
            }
    else:
        ok = False

    return BipPacket(
        ts_ns=ts_ns,
        src_ip=src_ip,
        src_port=src_port,
        dst_ip=dst_ip,
        dst_port=dst_port,
        bvlc_function=fn,
        bvlc_ok=ok,
        orig_ip=orig_ip,
        orig_port=orig_port,
        npdu=npdu,
        raw=raw[:length],
        bvlc_detail=detail,
    )


def _wrap(fn: int, body: bytes) -> bytes:
    total = 4 + len(body)
    return bytes([BVLC_TYPE_BIP, fn, total >> 8, total & 0xFF]) + body


def encode_unicast_npdu(npdu: bytes) -> bytes:
    return _wrap(ORIGINAL_UNICAST_NPDU, npdu)


def encode_broadcast_npdu(npdu: bytes) -> bytes:
    return _wrap(ORIGINAL_BROADCAST_NPDU, npdu)


def encode_distribute_broadcast(npdu: bytes) -> bytes:
    return _wrap(DISTRIBUTE_BROADCAST_TO_NETWORK, npdu)


def encode_forwarded_npdu(orig_ip: str, orig_port: int, npdu: bytes) -> bytes:
    return _wrap(FORWARDED_NPDU, _ip_bytes(orig_ip) + orig_port.to_bytes(2, "big") + npdu)


def encode_register_foreign_device(ttl_s: int) -> bytes:
    return _wrap(REGISTER_FOREIGN_DEVICE, int(ttl_s).to_bytes(2, "big"))


def encode_read_bdt() -> bytes:
    return _wrap(READ_BDT, b"")


def encode_read_fdt() -> bytes:
    return _wrap(READ_FDT, b"")


def encode_bvlc_result(code: int) -> bytes:
    return _wrap(BVLC_RESULT, int(code).to_bytes(2, "big"))


def encode_write_bdt(entries: list[dict]) -> bytes:
    """Encode a BVLC Write-Broadcast-Distribution-Table (0x01) message.

    Each entry is {"ip": str, "port": int (default 47808), "mask": str (default "255.255.255.255")}.
    """
    body = bytearray()
    for e in entries:
        ip = _ip_bytes(str(e["ip"]))
        port = int(e.get("port", DEFAULT_BIP_PORT))
        mask = _ip_bytes(str(e.get("mask", "255.255.255.255")))
        if not 1 <= port <= 65535:
            raise ValueError(f"invalid BDT port: {port}")
        body += ip + port.to_bytes(2, "big") + mask
    return _wrap(WRITE_BDT, bytes(body))


def encode_delete_fdt_entry(ip: str, port: int = DEFAULT_BIP_PORT) -> bytes:
    """Encode a BVLC Delete-Foreign-Device-Table-Entry (0x08) message."""
    if not 1 <= int(port) <= 65535:
        raise ValueError(f"invalid FDT port: {port}")
    return _wrap(DELETE_FDT_ENTRY, _ip_bytes(ip) + int(port).to_bytes(2, "big"))
