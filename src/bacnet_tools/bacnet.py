"""Minimal BACnet NPDU/APDU decoding and encoding: enough to name services,
match confirmed requests to responses, build routed NPDUs, and read I-Am vendor/instance."""

from __future__ import annotations

from dataclasses import dataclass

CONFIRMED_SERVICES = {
    0: "AcknowledgeAlarm", 1: "ConfirmedCOVNotification", 2: "ConfirmedEventNotification",
    3: "GetAlarmSummary", 4: "GetEnrollmentSummary", 5: "SubscribeCOV", 6: "AtomicReadFile",
    7: "AtomicWriteFile", 8: "AddListElement", 9: "RemoveListElement", 10: "CreateObject",
    11: "DeleteObject", 12: "ReadProperty", 13: "ReadPropertyConditional",
    14: "ReadPropertyMultiple", 15: "WriteProperty", 16: "WritePropertyMultiple",
    17: "DeviceCommunicationControl", 18: "ConfirmedPrivateTransfer",
    19: "ConfirmedTextMessage", 20: "ReinitializeDevice", 26: "ReadRange",
    27: "LifeSafetyOperation", 28: "SubscribeCOVProperty", 29: "GetEventInformation",
}
UNCONFIRMED_SERVICES = {
    0: "I-Am", 1: "I-Have", 2: "UnconfirmedCOVNotification",
    3: "UnconfirmedEventNotification", 4: "UnconfirmedPrivateTransfer",
    5: "UnconfirmedTextMessage", 6: "TimeSynchronization", 7: "Who-Has", 8: "Who-Is",
    9: "UTCTimeSynchronization",
}

PDU_CONFIRMED, PDU_UNCONFIRMED, PDU_SIMPLE_ACK, PDU_COMPLEX_ACK = 0, 1, 2, 3
PDU_SEGMENT_ACK, PDU_ERROR, PDU_REJECT, PDU_ABORT = 4, 5, 6, 7
RESPONSE_PDUS = frozenset({PDU_SIMPLE_ACK, PDU_COMPLEX_ACK, PDU_ERROR, PDU_REJECT, PDU_ABORT})

# Vendor IDs from the ASHRAE registry. Extend/override at runtime with --vendor-map ID=Name.
VENDOR_NAMES = {
    0: "ASHRAE", 1: "NIST", 2: "Trane", 3: "Daikin Applied Americas", 5: "Johnson Controls",
    6: "ABB", 7: "Siemens", 8: "Delta Controls", 10: "Schneider Electric", 11: "TAC",
    15: "Cornell", 16: "Carrier", 17: "Honeywell", 18: "Alerton", 19: "TAC AB",
    23: "York", 24: "Automated Logic", 28: "KMC Controls", 35: "Reliable Controls",
    36: "Tridium", 39: "Kieback & Peter", 53: "Daikin Industries", 80: "Sauter",
    82: "Mitsubishi Electric (Inazawa)", 91: "Trend Control Systems", 95: "Richards-Zeta",
    99: "Mitsubishi Electric (AC&R)", 129: "Distech Controls", 140: "Viconics",
    141: "Yaskawa", 171: "Cylon Controls", 173: "Mitsubishi Electric (BTS)",
    176: "Lutron", 178: "LOYTEC", 190: "Danfoss", 335: "Schneider Electric",
    421: "Mitsubishi Electric (Nagoya)", 423: "Belimo",
}


@dataclass(frozen=True)
class Npdu:
    control: int
    expecting_reply: bool
    network_message: int | None  # message type if this NPDU carries a network-layer message
    dnet: int | None
    snet: int | None
    payload: bytes  # APDU bytes (or network message body)
    dadr: bytes | None = None
    sadr: bytes | None = None


@dataclass(frozen=True)
class Apdu:
    pdu_type: int
    service: int | None
    invoke_id: int | None
    segmented: bool
    body: bytes  # bytes following the service choice
    more_follows: bool = False
    seq_num: int | None = None
    window_size: int | None = None

    @property
    def service_name(self) -> str:
        if self.service is None:
            return "?"
        table = UNCONFIRMED_SERVICES if self.pdu_type == PDU_UNCONFIRMED else CONFIRMED_SERVICES
        return table.get(self.service, f"service-{self.service}")


def parse_npdu(data: bytes) -> Npdu | None:
    if len(data) < 2 or data[0] != 1:
        return None
    control = data[1]
    i = 2
    dnet = snet = None
    dadr = sadr = None
    try:
        if control & 0x20:  # destination specifier
            dnet = (data[i] << 8) | data[i + 1]
            dlen = data[i + 2]
            dadr = data[i + 3 : i + 3 + dlen]
            if len(dadr) != dlen:
                return None
            i += 3 + dlen
        if control & 0x08:  # source specifier
            snet = (data[i] << 8) | data[i + 1]
            slen = data[i + 2]
            sadr = data[i + 3 : i + 3 + slen]
            if len(sadr) != slen:
                return None
            i += 3 + slen
        if control & 0x20:
            i += 1  # hop count
        if i > len(data):
            return None
        if control & 0x80:
            if i >= len(data):
                return None
            return Npdu(control, False, data[i], dnet, snet, data[i + 1 :], dadr=dadr, sadr=sadr)
    except IndexError:
        return None
    return Npdu(control, bool(control & 0x04), None, dnet, snet, data[i:], dadr=dadr, sadr=sadr)


def build_npdu(
    apdu: bytes,
    *,
    expecting_reply: bool = False,
    dnet: int | None = None,
    dadr: bytes = b"",
    snet: int | None = None,
    sadr: bytes = b"",
    hop_count: int = 255,
) -> bytes:
    """Build a BACnet NPDU wrapping `apdu` (local or routed)."""
    control = 0x04 if expecting_reply else 0x00
    if dnet is not None:
        control |= 0x20
    if snet is not None:
        control |= 0x08
    out = bytearray([0x01, control])
    if dnet is not None:
        out += dnet.to_bytes(2, "big") + bytes([len(dadr)]) + dadr
    if snet is not None:
        out += snet.to_bytes(2, "big") + bytes([len(sadr)]) + sadr
    if dnet is not None:
        out.append(hop_count & 0xFF)
    out += apdu
    return bytes(out)


def reroute_npdu(npdu_bytes: bytes, *, dnet: int | None = None, dadr: bytes = b"") -> bytes:
    """Return `npdu_bytes` unchanged if `dnet` is None, else rebuild with DNET/DADR routing."""
    if dnet is None:
        return npdu_bytes
    npdu = parse_npdu(npdu_bytes)
    if npdu is None:
        return npdu_bytes
    return build_npdu(npdu.payload, expecting_reply=npdu.expecting_reply, dnet=dnet, dadr=dadr)


def parse_apdu(b: bytes) -> Apdu | None:
    if not b:
        return None
    ptype = b[0] >> 4
    seg = bool(b[0] & 0x08)
    more = bool(b[0] & 0x04)
    try:
        if ptype == PDU_CONFIRMED:
            seq = b[3] if seg else None
            win = b[4] if seg else None
            i = 3 + (2 if seg else 0)
            return Apdu(ptype, b[i], b[2], seg, b[i + 1 :], more_follows=more, seq_num=seq, window_size=win)
        if ptype == PDU_UNCONFIRMED:
            return Apdu(ptype, b[1], None, False, b[2:])
        if ptype in (PDU_SIMPLE_ACK, PDU_ERROR):
            return Apdu(ptype, b[2], b[1], False, b[3:])
        if ptype == PDU_COMPLEX_ACK:
            seq = b[2] if seg else None
            win = b[3] if seg else None
            i = 2 + (2 if seg else 0)
            return Apdu(ptype, b[i], b[1], seg, b[i + 1 :], more_follows=more, seq_num=seq, window_size=win)
        if ptype == PDU_SEGMENT_ACK:
            return Apdu(ptype, None, b[1], False, b[4:], seq_num=b[2], window_size=b[3])
        if ptype in (PDU_REJECT, PDU_ABORT):
            return Apdu(ptype, None, b[1], False, b[2:])
    except IndexError:
        return None
    return None


def build_segment_ack(
    invoke_id: int,
    seq_num: int,
    window_size: int = 16,
    *,
    negative: bool = False,
    server: bool = False,
) -> bytes:
    """Build a BACnet SegmentACK APDU (PDU type 4)."""
    flags = 0x40 | (0x02 if negative else 0x00) | (0x01 if server else 0x00)
    return bytes([flags, invoke_id & 0xFF, seq_num & 0xFF, window_size & 0xFF])


def _read_tag(b: bytes, i: int):
    """Return (tag_number, value_bytes, next_index) or None."""
    if i >= len(b):
        return None
    t = b[i]
    number, context, lvt = t >> 4, bool(t & 0x08), t & 0x07
    i += 1
    if number == 15:
        if i >= len(b):
            return None
        number = b[i]
        i += 1
    if lvt == 5:
        if i >= len(b):
            return None
        lvt = b[i]
        i += 1
    if not context and number == 1:  # application BOOLEAN: value lives in the length field
        return number, b"", i
    if i + lvt > len(b):
        return None
    return number, b[i : i + lvt], i + lvt


def parse_i_am(body: bytes) -> dict | None:
    """Decode an I-Am body -> {instance, max_apdu, segmentation, vendor_id}."""
    tags = []
    i = 0
    while len(tags) < 4:
        tag = _read_tag(body, i)
        if tag is None:
            return None
        tags.append(tag)
        i = tag[2]
    (n0, v0, _), (n1, v1, _), (n2, v2, _), (n3, v3, _) = tags
    if (n0, n1, n2, n3) != (12, 2, 9, 2) or len(v0) != 4:
        return None
    obj = int.from_bytes(v0, "big")
    if obj >> 22 != 8:  # must be a Device object
        return None
    return {
        "instance": obj & 0x3FFFFF,
        "max_apdu": int.from_bytes(v1, "big"),
        "segmentation": int.from_bytes(v2, "big"),
        "vendor_id": int.from_bytes(v3, "big"),
    }


# --- encoders (used by the simulator and tests) -----------------------------

GLOBAL_BROADCAST_NPDU = bytes([1, 0x20, 0xFF, 0xFF, 0x00, 0xFF])


def encode_unsigned(value: int) -> bytes:
    n = max(1, (value.bit_length() + 7) // 8)
    return bytes([0x20 | n]) + value.to_bytes(n, "big")


def encode_i_am(instance: int, vendor_id: int, max_apdu: int = 480) -> bytes:
    obj = ((8 << 22) | instance).to_bytes(4, "big")
    apdu = (
        b"\x10\x00" + b"\xc4" + obj + encode_unsigned(max_apdu) + b"\x91\x03"
        + encode_unsigned(vendor_id)
    )
    return GLOBAL_BROADCAST_NPDU + apdu


def encode_who_is() -> bytes:
    return GLOBAL_BROADCAST_NPDU + b"\x10\x08"


def encode_read_property_request(invoke_id: int, obj_type: int, instance: int, prop: int = 85) -> bytes:
    obj = ((obj_type << 22) | instance).to_bytes(4, "big")
    return b"\x01\x04" + bytes([0x00, 0x05, invoke_id, 12, 0x0C]) + obj + bytes([0x19, prop])


def encode_read_property_ack(invoke_id: int, obj_type: int, instance: int, prop: int = 85) -> bytes:
    obj = ((obj_type << 22) | instance).to_bytes(4, "big")
    return (
        b"\x01\x00" + bytes([0x30, invoke_id, 12, 0x0C]) + obj
        + bytes([0x19, prop, 0x3E, 0x44, 0x42, 0xC8, 0x00, 0x00, 0x3F])
    )


ENGINEERING_UNITS = {
    2: "mA",
    3: "A",
    4: "ohms",
    5: "V",
    19: "kWh",
    27: "Hz",
    29: "%RH",
    37: "lux",
    38: "fc",
    47: "W",
    48: "kW",
    50: "Btu/h",
    52: "tons",
    53: "Pa",
    54: "kPa",
    55: "bar",
    56: "psi",
    58: "inH2O",
    62: "degC",
    63: "K",
    64: "degF",
    70: "days",
    71: "hr",
    72: "min",
    73: "s",
    77: "fpm",
    84: "cfm",
    87: "L/s",
    89: "gpm",
    95: "no-units",
    96: "ppm",
    98: "%",
    104: "rpm",
    122: "kohms",
    135: "m3/h",
    146: "MWh",
}


def build_who_is_router(dnet: int | None = None) -> bytes:
    """Build a Who-Is-Router-To-Network (NPDU network message 0x00) global broadcast."""
    body = dnet.to_bytes(2, "big") if dnet is not None else b""
    return bytes([1, 0xA0, 0xFF, 0xFF, 0x00, 0xFF, 0x00]) + body


def parse_i_am_router(payload: bytes) -> list[int]:
    """Parse network numbers from an I-Am-Router-To-Network (0x01) NPDU payload."""
    nets: list[int] = []
    for i in range(0, len(payload) - 1, 2):
        nets.append((payload[i] << 8) | payload[i + 1])
    return nets
