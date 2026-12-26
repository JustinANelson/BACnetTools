"""Human-readable decode of one MS/TP frame or BACnet/IP packet down through NPDU and APDU (pure, deterministic).

`decode(frame)` and `decode_bip(pkt)` return JSON-compatible dicts. They never raise on
damaged or unrecognised input: anything they cannot parse is described, not guessed at.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from . import bacnet
from .mstp.frames import (
    BACNET_DATA_TYPES,
    EXPECTING_REPLY,
    IPV6_ENCAPSULATION,
    POLL_FOR_MASTER,
    REPLY_POSTPONED,
    REPLY_TO_POLL_FOR_MASTER,
    TEST_REQUEST,
    TEST_RESPONSE,
    TOKEN,
    MstpFrame,
)

if TYPE_CHECKING:
    from .bip.bvlc import BipPacket

OBJECT_TYPES = {
    0: "analog-input", 1: "analog-output", 2: "analog-value", 3: "binary-input", 4: "binary-output",
    5: "binary-value", 6: "calendar", 7: "command", 8: "device", 9: "event-enrollment", 10: "file",
    11: "group", 12: "loop", 13: "multi-state-input", 14: "multi-state-output",
    15: "notification-class", 16: "program", 17: "schedule", 18: "averaging",
    19: "multi-state-value", 20: "trend-log", 21: "life-safety-point", 22: "life-safety-zone",
    23: "accumulator", 24: "pulse-converter", 25: "event-log", 26: "global-group",
    27: "trend-log-multiple", 28: "load-control", 29: "structured-view", 30: "access-door",
}
PROPERTIES = {
    4: "active-text", 8: "all", 12: "application-software-version", 28: "description",
    36: "event-state", 44: "firmware-revision", 46: "inactive-text",
    62: "max-apdu-length-accepted", 70: "model-name", 75: "object-identifier",
    76: "object-list", 77: "object-name", 79: "object-type", 81: "out-of-service",
    85: "present-value", 87: "priority-array", 103: "reliability",
    104: "relinquish-default", 107: "segmentation-supported", 110: "state-text",
    111: "status-flags", 112: "system-status", 117: "units",
    120: "vendor-identifier", 121: "vendor-name",
}
ERROR_CLASSES = {0: "device", 1: "object", 2: "property", 3: "resources", 4: "security",
                 5: "services", 6: "vt", 7: "communication"}
ERROR_CODES = {9: "invalid-data-type", 26: "password-failure", 29: "service-request-denied", 31: "unknown-object", 32: "unknown-property",
               37: "value-out-of-range", 40: "write-access-denied"}
NETWORK_MESSAGES = {
    0: "Who-Is-Router-To-Network", 1: "I-Am-Router-To-Network", 2: "I-Could-Be-Router-To-Network",
    3: "Reject-Message-To-Network", 4: "Router-Busy-To-Network", 5: "Router-Available-To-Network",
    6: "Initialize-Routing-Table", 7: "Initialize-Routing-Table-Ack",
    8: "Establish-Connection-To-Network", 9: "Disconnect-Connection-To-Network",
}
PDU_NAMES = {0: "confirmed-request", 1: "unconfirmed-request", 2: "simple-ack", 3: "complex-ack",
             4: "segment-ack", 5: "error", 6: "reject", 7: "abort"}

SVC_READ_PROPERTY, SVC_READ_PROPERTY_MULTIPLE, SVC_WRITE_PROPERTY = 12, 14, 15
UNCONF_I_AM, UNCONF_WHO_IS = 0, 8


# --- BACnet tag helpers -------------------------------------------------------

def _tag(b: bytes, i: int):
    """-> (number, is_context, lvt, value_start, value_len) or None.

    For context opening/closing tags lvt is 6/7 and value_len is 0.
    """
    if i >= len(b):
        return None
    t = b[i]
    number, ctx, lvt = t >> 4, bool(t & 0x08), t & 0x07
    i += 1
    if number == 15:
        if i >= len(b):
            return None
        number = b[i]
        i += 1
    if ctx and lvt in (6, 7):
        return number, True, lvt, i, 0
    if not ctx and number == 1:  # application BOOLEAN: value in lvt
        return number, False, lvt, i, 0
    if lvt == 5:
        if i >= len(b):
            return None
        lvt = b[i]
        i += 1
    if i + lvt > len(b):
        return None
    return number, ctx, lvt, i, lvt


def _object_id(raw: bytes) -> str:
    v = int.from_bytes(raw, "big")
    otype, inst = v >> 22, v & 0x3FFFFF
    return f"{OBJECT_TYPES.get(otype, f'object-type-{otype}')},{inst}"


def _ctx_value(b: bytes, i: int, number: int):
    """Read context tag `number`; -> (value_bytes, next_index) or None."""
    t = _tag(b, i)
    if t is None or not t[1] or t[0] != number or t[2] in (6, 7):
        return None
    _, _, _, start, ln = t
    return b[start : start + ln], start + ln


def _app_value(b: bytes, i: int):
    """Decode one application-tagged value -> (text, next_index) or None."""
    t = _tag(b, i)
    if t is None or t[1]:
        return None
    number, _, lvt, start, ln = t
    v = b[start : start + ln]
    if number == 0:
        text = "null"
    elif number == 1:
        text = "true" if lvt else "false"
    elif number == 2:
        text = str(int.from_bytes(v, "big"))
    elif number == 3:
        text = str(int.from_bytes(v, "big", signed=True))
    elif number == 4 and ln == 4:
        text = f"{struct.unpack('>f', v)[0]:.6g}"
    elif number == 5 and ln == 8:
        text = f"{struct.unpack('>d', v)[0]:.10g}"
    elif number == 7 and ln >= 1:
        text = '"' + bacnet.decode_char_string(v) + '"'
    elif number == 9:
        text = str(int.from_bytes(v, "big"))
    elif number == 12 and ln == 4:
        text = _object_id(v)
    else:
        text = f"tag{number}:{v.hex()}"
    return text, start + ln


def _property_name(raw: bytes) -> str:
    pid = int.from_bytes(raw, "big")
    return PROPERTIES.get(pid, f"property-{pid}")


def _obj_prop(body: bytes):
    """Common prefix of ReadProperty/WriteProperty/ack: ctx0 objectId, ctx1 property, [ctx2 index]."""
    a = _ctx_value(body, 0, 0)
    if a is None or len(a[0]) != 4:
        return None
    b = _ctx_value(body, a[1], 1)
    if b is None:
        return None
    out = {"object": _object_id(a[0]), "property": _property_name(b[0])}
    nxt = b[1]
    c = _ctx_value(body, nxt, 2)
    if c is not None:
        out["index"] = int.from_bytes(c[0], "big")
        nxt = c[1]
    out["_next"] = nxt
    return out


def _wrapped_values(body: bytes, i: int, opener: int = 0x3E, closer: int = 0x3F):
    """Values between a context-3 opening/closing pair -> (values, index after closer or -1).

    Stops with '...' at anything nested or undecodable (index is then -1).
    """
    if i >= len(body) or body[i] != opener:
        return [], -1
    i += 1
    out: list[str] = []
    while i < len(body) and body[i] != closer:
        r = _app_value(body, i)
        if r is None or len(out) >= 6:
            return out + ["..."], -1
        out.append(r[0])
        i = r[1]
    return out, (i + 1 if i < len(body) else -1)


def _fmt_prop(d: dict) -> str:
    idx = f"[{d['index']}]" if "index" in d else ""
    return f"{d['object']} {d['property']}{idx}"


def _read_property_multiple(body: bytes) -> str:
    objs, i = [], 0
    while i < len(body):
        o = _ctx_value(body, i, 0)
        if o is None or len(o[0]) != 4 or o[1] >= len(body) or body[o[1]] != 0x1E:
            break
        i = o[1] + 1
        props = []
        while i < len(body) and body[i] != 0x1F:
            p = _ctx_value(body, i, 0)
            if p is None:
                return f"{len(objs) + 1}+ objects (truncated)"
            props.append(_property_name(p[0]))
            i = p[1]
            ix = _ctx_value(body, i, 1)
            if ix is not None:
                i = ix[1]
        i += 1
        objs.append((_object_id(o[0]), props))
    if not objs:
        return ""
    first, props = objs[0]
    shown = ",".join(props[:3]) + ("..." if len(props) > 3 else "")
    more = f" (+{len(objs) - 1} more objects)" if len(objs) > 1 else ""
    return f"{first} {shown}{more}"


def _error_text(body: bytes) -> str:
    a = _app_value(body, 0)
    b = _app_value(body, a[1]) if a else None
    if not a or not b:
        return ""
    cls, code = int(a[0]) if a[0].isdigit() else -1, int(b[0]) if b[0].isdigit() else -1
    return f"{ERROR_CLASSES.get(cls, cls)} / {ERROR_CODES.get(code, code)}"


# --- APDU / NPDU ---------------------------------------------------------------

def _decode_apdu(apdu: bacnet.Apdu, out: dict, vendor_names: dict[int, str]) -> str:
    kind = PDU_NAMES.get(apdu.pdu_type, f"pdu-{apdu.pdu_type}")
    out["apdu"] = {"pdu": kind, "service": apdu.service_name if apdu.service is not None else None,
                   "invoke_id": apdu.invoke_id, "segmented": apdu.segmented}
    out["service"] = apdu.service_name if apdu.service is not None else kind
    out["invoke_id"] = apdu.invoke_id
    name, inv = apdu.service_name, apdu.invoke_id
    t = apdu.pdu_type
    if t == bacnet.PDU_UNCONFIRMED:
        if apdu.service == UNCONF_I_AM:
            iam = bacnet.parse_i_am(apdu.body)
            if iam:
                out["apdu"].update(iam)
                v = iam["vendor_id"]
                vn = vendor_names.get(v) or bacnet.VENDOR_NAMES.get(v)
                out["device_instance"], out["vendor_id"] = iam["instance"], v
                out["vendor"] = vn
                return f"I-Am device,{iam['instance']} vendor {v}" + (f" ({vn})" if vn else "")
            return "I-Am (undecodable)"
        if apdu.service == UNCONF_WHO_IS:
            lo = _ctx_value(apdu.body, 0, 0)
            hi = _ctx_value(apdu.body, lo[1], 1) if lo else None
            if lo and hi:
                return f"Who-Is {int.from_bytes(lo[0], 'big')}-{int.from_bytes(hi[0], 'big')}"
            return "Who-Is (all devices)"
        return name
    if t == bacnet.PDU_CONFIRMED:
        detail = ""
        if apdu.service == SVC_READ_PROPERTY or apdu.service == SVC_WRITE_PROPERTY:
            d = _obj_prop(apdu.body)
            if d:
                detail = _fmt_prop(d)
                if apdu.service == SVC_WRITE_PROPERTY:
                    vals, after = _wrapped_values(apdu.body, d["_next"])
                    prio = _ctx_value(apdu.body, after, 4) if after >= 0 else None
                    detail += " = " + (" ".join(vals) if vals else "?")
                    if prio:
                        detail += f" @priority {int.from_bytes(prio[0], 'big')}"
        elif apdu.service == SVC_READ_PROPERTY_MULTIPLE:
            detail = _read_property_multiple(apdu.body)
        return f"{name} request #{inv} {detail}".rstrip()
    if t == bacnet.PDU_COMPLEX_ACK:
        detail = ""
        if apdu.service == SVC_READ_PROPERTY:
            d = _obj_prop(apdu.body)
            if d:
                vals, _ = _wrapped_values(apdu.body, d["_next"])
                detail = _fmt_prop(d) + (" = " + " ".join(vals) if vals else "")
        return f"{name} ack #{inv} {detail}".rstrip()
    if t == bacnet.PDU_SIMPLE_ACK:
        return f"{name} ack #{inv}"
    if t == bacnet.PDU_ERROR:
        out["error_flag"] = True
        return f"{name} error #{inv} {_error_text(apdu.body)}".rstrip()
    if t == bacnet.PDU_REJECT:
        out["error_flag"] = True
        return f"Reject #{inv} reason {apdu.body[0] if apdu.body else '?'}"
    if t == bacnet.PDU_ABORT:
        out["error_flag"] = True
        return f"Abort #{inv} reason {apdu.body[0] if apdu.body else '?'}"
    return kind


def decode_npdu_apdu(npdu_bytes: bytes, vendor_names: dict[int, str] | None = None) -> dict:
    """Decode raw NPDU (+ APDU) bytes into a JSON-compatible dict (shared by MS/TP & BACnet/IP)."""
    vendor_names = vendor_names or {}
    out: dict = {
        "service": None,
        "invoke_id": None,
        "pdu_type": None,
        "dnet": None,
        "dadr": None,
        "snet": None,
        "sadr": None,
        "device_instance": None,
        "vendor_id": None,
        "vendor": None,
        "error_flag": False,
        "info": "",
    }
    npdu = bacnet.parse_npdu(npdu_bytes)
    if npdu is None:
        out["info"] = f"{len(npdu_bytes)} bytes, not a BACnet NPDU"
        return out
    out["npdu"] = {
        "control": npdu.control,
        "expecting_reply": npdu.expecting_reply,
        "dnet": npdu.dnet,
        "dadr": npdu.dadr.hex() if npdu.dadr is not None else None,
        "snet": npdu.snet,
        "sadr": npdu.sadr.hex() if npdu.sadr is not None else None,
        "network_message": npdu.network_message,
    }
    out["dnet"], out["dadr"] = npdu.dnet, out["npdu"]["dadr"]
    out["snet"], out["sadr"] = npdu.snet, out["npdu"]["sadr"]

    route = ""
    if npdu.dnet is not None:
        route += f" [to net {npdu.dnet}]"
    if npdu.snet is not None:
        route += f" [from net {npdu.snet}]"
    if npdu.network_message is not None:
        nm = NETWORK_MESSAGES.get(npdu.network_message, f"0x{npdu.network_message:02x}")
        out["service"] = nm
        out["info"] = f"network: {nm}{route}"
        return out

    apdu = bacnet.parse_apdu(npdu.payload)
    if apdu is None:
        out["info"] = f"BACnet NPDU, APDU not decodable ({len(npdu.payload)} bytes){route}"
        return out
    out["pdu_type"] = apdu.pdu_type
    out["info"] = _decode_apdu(apdu, out, vendor_names) + route
    return out


def _decode_data(frame: MstpFrame, out: dict, vendor_names: dict[int, str]) -> str:
    if not frame.data_crc_ok:
        return f"{frame.length} data bytes, data CRC bad (payload not decoded)"
    res = decode_npdu_apdu(frame.data, vendor_names)
    for k in ("npdu", "apdu", "service", "invoke_id", "device_instance", "vendor_id"):
        if k in res and res[k] is not None:
            out[k] = res[k]
    return res["info"]


def decode(frame: MstpFrame, vendor_names: dict[int, str] | None = None) -> dict:
    vendor_names = vendor_names or {}
    out: dict = {
        "ts_ns": frame.ts_ns, "type": frame.type_name, "type_id": frame.frame_type,
        "src": frame.src, "dst": frame.dst, "len": frame.length, "wire_bytes": frame.wire_bytes,
        "ok": frame.ok, "header_crc_ok": frame.header_crc_ok, "data_crc_ok": frame.data_crc_ok,
        "service": None, "invoke_id": None, "device_instance": None, "vendor_id": None,
        "hex": frame.raw.hex(),
    }
    t = frame.frame_type
    if not frame.header_crc_ok:
        info = "header CRC bad (addresses and type untrusted)"
    elif t == TOKEN:
        info = f"{frame.src} passes token to {frame.dst}"
    elif t == POLL_FOR_MASTER:
        info = f"{frame.src} polls: is {frame.dst} a master?"
    elif t == REPLY_TO_POLL_FOR_MASTER:
        info = f"{frame.src} replies: master present"
    elif t == REPLY_POSTPONED:
        info = f"{frame.src} postpones reply to {frame.dst}"
    elif t in (TEST_REQUEST, TEST_RESPONSE):
        info = f"{frame.length} test bytes"
    elif t in BACNET_DATA_TYPES:
        info = _decode_data(frame, out, vendor_names)
        if t in EXPECTING_REPLY:
            info += "  (reply expected)"
    elif t == IPV6_ENCAPSULATION:
        info = f"IPv6 over MS/TP, {len(frame.data)} bytes"
    elif t >= 128:
        info = f"proprietary frame, {frame.length} bytes"
    else:
        info = f"reserved frame type, {frame.length} bytes"
    if frame.header_crc_ok and not frame.data_crc_ok and t in BACNET_DATA_TYPES:
        pass  # message already says so
    elif frame.header_crc_ok and not frame.data_crc_ok:
        info += "  [data CRC bad]"
    out["info"] = info
    return out


def decode_bip(pkt: BipPacket, vendor_names: dict[int, str] | None = None) -> dict:
    """Decode one BACnet/IP BVLC packet into a JSON-compatible dict (pure, deterministic)."""
    from .bip.bvlc import BVLC_NAMES, BVLC_RESULT_CODES

    vendor_names = vendor_names or {}
    fn_name = BVLC_NAMES.get(pkt.bvlc_function, f"BVLC-0x{pkt.bvlc_function:02x}")
    out: dict = {
        "ts_ns": pkt.ts_ns,
        "type": fn_name,
        "type_id": pkt.bvlc_function,
        "src": pkt.src_addr,
        "dst": pkt.dst_addr,
        "orig": pkt.orig_addr,
        "len": len(pkt.npdu),
        "wire_bytes": len(pkt.raw),
        "ok": pkt.bvlc_ok,
        "service": None,
        "invoke_id": None,
        "pdu_type": None,
        "dnet": None,
        "dadr": None,
        "snet": None,
        "sadr": None,
        "device_instance": None,
        "vendor_id": None,
        "vendor": None,
        "error_flag": False,
        "hex": pkt.raw.hex(),
    }
    if not pkt.bvlc_ok:
        out["info"] = f"malformed {fn_name} ({len(pkt.raw)} bytes)"
        return out

    detail = pkt.bvlc_detail or {}
    if pkt.npdu:
        res = decode_npdu_apdu(pkt.npdu, vendor_names)
        for k in ("npdu", "apdu", "service", "invoke_id", "pdu_type", "dnet", "dadr",
                  "snet", "sadr", "device_instance", "vendor_id", "vendor", "error_flag"):
            if res.get(k) is not None:
                out[k] = res[k]
        info = res["info"]
        if pkt.orig_addr:
            info = f"[from {pkt.orig_addr}] {info}"
        out["info"] = info
        return out

    if "result_code" in detail:
        rc = detail["result_code"]
        rc_text = BVLC_RESULT_CODES.get(rc, f"0x{rc:04x}")
        out["error_flag"] = rc != 0
        out["info"] = f"BVLC-Result: {rc_text} (0x{rc:04x})"
    elif "ttl" in detail:
        out["info"] = f"Register-Foreign-Device TTL={detail['ttl']}s"
    elif "bdt_entries" in detail:
        out["info"] = f"{fn_name}: {len(detail['bdt_entries'])} BDT entries"
    elif "fdt_entries" in detail:
        out["info"] = f"{fn_name}: {len(detail['fdt_entries'])} FDT entries"
    elif "delete_ip" in detail:
        out["info"] = f"Delete-FDT-Entry {detail['delete_ip']}:{detail['delete_port']}"
    else:
        out["info"] = fn_name
    return out
