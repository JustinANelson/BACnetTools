"""BACnet/IP (Annex J) UDP client: Who-Is discovery, ReadProperty, WriteProperty,
device object-list walk, and BBMD BDT/FDT queries (I/O adapter, stdlib socket only)."""

from __future__ import annotations

import datetime
import socket
import time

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
    SVC_READ_PROPERTY_MULTIPLE,
    WRITABLE_OBJECT_TYPES,
    build_acknowledge_alarm,
    build_device_comm_control,
    build_get_alarm_summary,
    build_get_event_information,
    build_read_property,
    build_read_property_multiple,
    build_read_range,
    build_reinitialize_device,
    build_subscribe_cov,
    build_time_sync,
    build_who_has,
    build_who_is,
    build_write_property,
    build_write_property_multiple,
    collect_object_list,
    decode_client_response,
    decode_cov_notification,
    decode_event_summary,
    decode_read_range_ack,
    decode_rpm_ack,
    parse_i_have,
    walk_completeness,
)
from .bvlc import (
    BVLC_RESULT,
    DEFAULT_BIP_PORT,
    READ_BDT_ACK,
    READ_FDT_ACK,
    decode_bvlc,
    encode_broadcast_npdu,
    encode_delete_fdt_entry,
    encode_distribute_broadcast,
    encode_read_bdt,
    encode_read_fdt,
    encode_register_foreign_device,
    encode_unicast_npdu,
    encode_write_bdt,
)


def _open_udp(bind_ip: str = "0.0.0.0", port: int = 0, broadcast: bool = False) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if broadcast:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind((bind_ip, port))
    return sock


def _open_discovery_udp(bind_ip: str, port: int) -> tuple[socket.socket, bool]:
    """Open UDP socket for discovery; if port 47808 is busy, fall back to ephemeral port 0."""
    try:
        return _open_udp(bind_ip, port, broadcast=True), False
    except OSError:
        if port == DEFAULT_BIP_PORT:
            return _open_udp(bind_ip, 0, broadcast=True), True
        raise


def discover_with_meta(
    bind_ip: str = "0.0.0.0",
    port: int = DEFAULT_BIP_PORT,
    broadcast_ip: str = "255.255.255.255",
    target_port: int = DEFAULT_BIP_PORT,
    low: int | None = None,
    high: int | None = None,
    timeout: float = 3.0,
    bbmd: tuple[str, int] | None = None,
    vendor_names: dict[int, str] | None = None,
) -> tuple[list[dict], bool]:
    """Send Who-Is and collect I-Am responses; returns (devices, used_fallback_port)."""
    vendors = {**bacnet.VENDOR_NAMES, **(vendor_names or {})}
    found: dict[tuple[str, int, int], dict] = {}
    sock, fallback = _open_discovery_udp(bind_ip, port)
    with sock:
        who_is = build_who_is(low, high)
        if bbmd is not None:
            sock.sendto(encode_register_foreign_device(60), bbmd)
            sock.settimeout(0.3)
            try:
                sock.recvfrom(1500)
            except TimeoutError:
                pass
            sock.sendto(encode_distribute_broadcast(who_is), bbmd)
        else:
            sock.sendto(encode_broadcast_npdu(who_is), (broadcast_ip, target_port))

        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            sock.settimeout(min(0.25, rem))
            try:
                data, (src_ip, src_port) = sock.recvfrom(2048)
            except TimeoutError:
                continue
            pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
            if pkt is None or not pkt.bvlc_ok or not pkt.npdu:
                continue
            npdu = bacnet.parse_npdu(pkt.npdu)
            if npdu is None or npdu.network_message is not None:
                continue
            apdu = bacnet.parse_apdu(npdu.payload)
            if apdu is None or apdu.pdu_type != bacnet.PDU_UNCONFIRMED or apdu.service != 0:
                continue
            iam = bacnet.parse_i_am(apdu.body)
            if not iam:
                continue
            eff_ip = pkt.orig_ip or src_ip
            eff_port = pkt.orig_port or src_port
            inst = iam["instance"]
            vid = iam["vendor_id"]
            found[(eff_ip, eff_port, inst)] = {
                "ip": eff_ip,
                "port": eff_port,
                "instance": inst,
                "vendor_id": vid,
                "vendor": vendors.get(vid, f"vendor-{vid}"),
                "max_apdu": iam["max_apdu"],
                "segmentation": iam["segmentation"],
                "snet": npdu.snet,
                "sadr": npdu.sadr.hex() if npdu.sadr else None,
            }
    return sorted(found.values(), key=lambda d: (d["instance"], d["ip"])), fallback


def discover(
    bind_ip: str = "0.0.0.0",
    port: int = DEFAULT_BIP_PORT,
    broadcast_ip: str = "255.255.255.255",
    target_port: int = DEFAULT_BIP_PORT,
    low: int | None = None,
    high: int | None = None,
    timeout: float = 3.0,
    bbmd: tuple[str, int] | None = None,
    vendor_names: dict[int, str] | None = None,
) -> list[dict]:
    """Send Who-Is and collect I-Am responses."""
    devs, _ = discover_with_meta(
        bind_ip=bind_ip, port=port, broadcast_ip=broadcast_ip, target_port=target_port,
        low=low, high=high, timeout=timeout, bbmd=bbmd, vendor_names=vendor_names,
    )
    return devs


def _request_apdu(
    sock: socket.socket,
    target_ip: str,
    target_port: int,
    npdu_bytes: bytes,
    invoke_id: int,
    *,
    timeout: float = 3.0,
    retries: int = 1,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> tuple[bacnet.Apdu, str]:
    """Send a confirmed request and return `(complete response APDU, source address)`.

    Only the addressed device can answer: replies from another address, for another
    service, or from another routed station are ignored. Segmented replies are
    returned whole or not at all.
    """
    peer = (socket.gethostbyname(target_ip), target_port)
    out_raw = encode_unicast_npdu(npdu_bytes)
    req_npdu = bacnet.parse_npdu(npdu_bytes)
    request = bacnet.parse_apdu(req_npdu.payload) if req_npdu else None
    service = request.service if request else None
    problem = "no BACnet/IP response"
    for _attempt in range(retries + 1):
        sock.sendto(out_raw, peer)
        deadline = time.monotonic() + timeout
        segments = bacnet.SegmentReassembler()
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                if segments.chunks:
                    problem = f"incomplete segmented response ({len(segments.chunks)} segment(s) received)"
                break
            sock.settimeout(min(0.25, rem))
            try:
                data, src = sock.recvfrom(4096)
            except TimeoutError:
                continue
            if src != peer:
                continue
            pkt = decode_bvlc(data, src_ip=src[0], src_port=src[1])
            if pkt is None or not pkt.bvlc_ok or not pkt.npdu:
                continue
            npdu = bacnet.parse_npdu(pkt.npdu)
            if npdu is None or npdu.network_message is not None:
                continue
            if dnet is not None and npdu.snet is not None and (npdu.snet, npdu.sadr or b"") != (dnet, dadr):
                continue
            apdu = bacnet.parse_apdu(npdu.payload)
            if apdu is None or apdu.pdu_type not in bacnet.RESPONSE_PDUS or apdu.invoke_id != invoke_id & 0xFF:
                continue
            if apdu.service is not None and service is not None and apdu.service != service:
                continue
            if not apdu.segmented:
                return apdu, f"{src[0]}:{src[1]}"
            before = len(segments.chunks)
            ack, whole = segments.add(apdu)
            if ack is not None:
                seg_ack = bacnet.build_segment_ack(
                    invoke_id, ack[0], window_size=apdu.window_size or 1, negative=ack[1]
                )
                sock.sendto(encode_unicast_npdu(bacnet.build_npdu(seg_ack, dnet=dnet, dadr=dadr)), peer)
            if whole is not None:
                return whole, f"{src[0]}:{src[1]}"
            if len(segments.chunks) > before:
                deadline = time.monotonic() + timeout
    raise TimeoutError(f"{problem} from {target_ip}:{target_port} within {timeout}s")


def _send_confirmed_on_sock(
    sock: socket.socket,
    target_ip: str,
    target_port: int,
    npdu_bytes: bytes,
    invoke_id: int,
    *,
    timeout: float = 3.0,
    retries: int = 1,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> dict:
    """Send a confirmed NPDU on an open UDP socket and decode the response."""
    apdu, src = _request_apdu(
        sock, target_ip, target_port, npdu_bytes, invoke_id,
        timeout=timeout, retries=retries, dnet=dnet, dadr=dadr,
    )
    resp = decode_client_response(apdu, src) or {"ok": False, "error": "unexpected response"}
    if apdu.pdu_type == bacnet.PDU_COMPLEX_ACK and apdu.service == SVC_READ_PROPERTY_MULTIPLE:
        resp["objects"] = decode_rpm_ack(apdu)
    return resp


def _send_confirmed(
    target_ip: str,
    target_port: int,
    npdu_bytes: bytes,
    invoke_id: int,
    *,
    bind_ip: str = "0.0.0.0",
    local_port: int = 0,
    timeout: float = 3.0,
    retries: int = 1,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> dict:
    with _open_udp(bind_ip, local_port) as sock:
        return _send_confirmed_on_sock(
            sock, target_ip, target_port, npdu_bytes, invoke_id,
            timeout=timeout, retries=retries, dnet=dnet, dadr=dadr,
        )


def read_property(
    target_ip: str,
    obj_type: int,
    instance: int,
    prop_id: int = PROP_PRESENT_VALUE,
    *,
    array_index: int | None = None,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    local_port: int = 0,
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    npdu = build_read_property(
        invoke_id, obj_type, instance, prop_id, array_index, dnet=dnet, dadr=dadr
    )
    return _send_confirmed(
        target_ip, target_port, npdu, invoke_id,
        bind_ip=bind_ip, local_port=local_port, timeout=timeout, dnet=dnet, dadr=dadr,
    )


def write_property(
    target_ip: str,
    obj_type: int,
    instance: int,
    value: float | int | bool | str,
    *,
    prop_id: int = PROP_PRESENT_VALUE,
    value_type: str | None = None,
    priority: int | None = None,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    local_port: int = 0,
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 2,
) -> dict:
    npdu = build_write_property(
        invoke_id, obj_type, instance, prop_id, value, value_type, priority, dnet=dnet, dadr=dadr
    )
    return _send_confirmed(
        target_ip, target_port, npdu, invoke_id,
        bind_ip=bind_ip, local_port=local_port, timeout=timeout, dnet=dnet, dadr=dadr,
    )


def walk_device(
    target_ip: str,
    *,
    device_instance: int | None = None,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> dict:
    """Discover (if needed) and read a device's metadata and object-list using one UDP socket."""
    with _open_udp(bind_ip, 0) as sock:
        invoke = 1

        def next_iid() -> int:
            nonlocal invoke
            iid = invoke
            invoke = (invoke % 254) + 1
            return iid

        def rp(ot: int, inst: int, prop: int, idx: int | None = None) -> dict:
            iid = next_iid()
            npdu = build_read_property(iid, ot, inst, prop, idx, dnet=dnet, dadr=dadr)
            try:
                return _send_confirmed_on_sock(
                    sock, target_ip, target_port, npdu, iid,
                    timeout=timeout, retries=1, dnet=dnet, dadr=dadr,
                )
            except (TimeoutError, OSError):
                return {"ok": False, "error": "timeout"}

        if device_instance is None:
            # ASHRAE 135 wildcard Device instance 4194303 works for direct & routed targets
            wc = rp(OBJ_DEVICE, 4194303, PROP_OBJECT_IDENTIFIER)
            val = wc.get("value")
            if wc.get("ok") and isinstance(val, tuple) and len(val) == 2 and val[0] == OBJ_DEVICE:
                device_instance = int(val[1])
            elif dnet is None:
                devs = discover(
                    bind_ip=bind_ip, port=0, broadcast_ip=target_ip,
                    target_port=target_port, timeout=min(timeout, 1.5),
                )
                if devs:
                    device_instance = devs[0]["instance"]
            if device_instance is None:
                raise TimeoutError(f"could not discover device instance at {target_ip}:{target_port}")

        dev_name = rp(OBJ_DEVICE, device_instance, PROP_OBJECT_NAME).get("value")
        vendor_name = rp(OBJ_DEVICE, device_instance, PROP_VENDOR_NAME).get("value")
        model_name = rp(OBJ_DEVICE, device_instance, PROP_MODEL_NAME).get("value")

        dev_inst = device_instance
        obj_ids, expected, missing = collect_object_list(
            lambda idx: rp(OBJ_DEVICE, dev_inst, PROP_OBJECT_LIST, idx=idx)
        )
        if expected is None:  # no array access: ask for the whole list at once
            all_res = rp(OBJ_DEVICE, device_instance, PROP_OBJECT_LIST)
            vals = all_res.get("value")
            entries = [vals] if isinstance(vals, tuple) else vals
            if all_res.get("ok") and isinstance(entries, list):
                obj_ids = [(int(v[0]), int(v[1])) for v in entries if isinstance(v, tuple) and len(v) == 2]
                expected = len(entries)

        unread = 0
        filtered = [(ot, inst) for ot, inst in obj_ids if not (ot == OBJ_DEVICE and inst == device_instance)]
        objects: list[dict] = []
        chunk_size = 8
        for start in range(0, len(filtered), chunk_size):
            chunk = filtered[start : start + chunk_size]
            specs = [(ot, inst, [PROP_OBJECT_NAME, PROP_PRESENT_VALUE, PROP_UNITS]) for ot, inst in chunk]
            rpm_ok = False
            try:
                iid = next_iid()
                npdu = build_read_property_multiple(iid, specs, dnet=dnet, dadr=dadr)
                rpm = _send_confirmed_on_sock(
                    sock, target_ip, target_port, npdu, iid,
                    timeout=timeout, retries=0, dnet=dnet, dadr=dadr,
                )
                if rpm.get("ok") and rpm.get("objects"):
                    rpm_map: dict[tuple[int, int], dict[int, object]] = {}
                    for entry in rpm["objects"]:
                        obj_str = str(entry.get("object", ""))
                        if "," not in obj_str:
                            continue
                        t_str, i_str = obj_str.split(",", 1)
                        # match back to chunk by type_name and instance
                        for ot, inst in chunk:
                            if OBJECT_TYPE_NAMES.get(ot, f"type-{ot}") == t_str and str(inst) == i_str:
                                rpm_map[(ot, inst)] = {
                                    int(p["property"]): p["value"]
                                    for p in entry.get("properties", [])
                                    if "value" in p
                                }
                    if rpm_map:
                        rpm_ok = True
                        for ot, inst in chunk:
                            pm = rpm_map.get((ot, inst), {})
                            uid = pm.get(PROP_UNITS)
                            objects.append({
                                "obj_type": ot,
                                "type_name": OBJECT_TYPE_NAMES.get(ot, f"object-{ot}"),
                                "instance": inst,
                                "name": pm.get(PROP_OBJECT_NAME),
                                "present_value": pm.get(PROP_PRESENT_VALUE),
                                "units": uid,
                                "unit_name": bacnet.ENGINEERING_UNITS.get(uid) if isinstance(uid, int) else None,
                            })
            except (TimeoutError, OSError, ValueError):
                rpm_ok = False

            if not rpm_ok:
                for ot, inst in chunk:
                    name_r = rp(ot, inst, PROP_OBJECT_NAME)
                    val_r = rp(ot, inst, PROP_PRESENT_VALUE)
                    if "timeout" in (name_r.get("error"), val_r.get("error")):
                        unread += 1
                    objects.append({
                        "obj_type": ot,
                        "type_name": OBJECT_TYPE_NAMES.get(ot, f"object-{ot}"),
                        "instance": inst,
                        "name": name_r.get("value") if name_r.get("ok") else None,
                        "present_value": val_r.get("value") if val_r.get("ok") else None,
                        "units": None,
                        "unit_name": None,
                    })

    return {
        "ip": target_ip,
        "port": target_port,
        "instance": device_instance,
        "name": dev_name,
        "vendor_name": vendor_name,
        "model_name": model_name,
        "objects": objects,
        **walk_completeness(expected, missing, unread),
    }


def _bvlc_query(bbmd_ip: str, target_port: int, payload: bytes, expected_fn: int, timeout: float = 3.0) -> dict:
    with _open_udp("0.0.0.0", 0) as sock:
        sock.sendto(payload, (bbmd_ip, target_port))
        sock.settimeout(timeout)
        data, (src_ip, src_port) = sock.recvfrom(4096)
        pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
        if pkt is None or not pkt.bvlc_ok:
            raise ValueError("malformed BVLC response from BBMD")
        if pkt.bvlc_function == BVLC_RESULT:
            detail = pkt.bvlc_detail or {}
            raise ValueError(f"BBMD returned BVLC-Result: {detail.get('result_name', detail)}")
        if pkt.bvlc_function != expected_fn:
            raise ValueError(f"unexpected BVLC function 0x{pkt.bvlc_function:02x}")
        return pkt.bvlc_detail or {}


def read_bdt(bbmd_ip: str, *, target_port: int = DEFAULT_BIP_PORT, timeout: float = 3.0) -> list[dict]:
    return _bvlc_query(bbmd_ip, target_port, encode_read_bdt(), READ_BDT_ACK, timeout).get("bdt_entries", [])


def read_fdt(bbmd_ip: str, *, target_port: int = DEFAULT_BIP_PORT, timeout: float = 3.0) -> list[dict]:
    return _bvlc_query(bbmd_ip, target_port, encode_read_fdt(), READ_FDT_ACK, timeout).get("fdt_entries", [])


def read_property_multiple(
    target_ip: str,
    specs: list[tuple[int, int, list[int]]],
    *,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    local_port: int = 0,
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 3,
) -> dict:
    npdu = build_read_property_multiple(invoke_id, specs, dnet=dnet, dadr=dadr)
    return _send_confirmed(
        target_ip, target_port, npdu, invoke_id,
        bind_ip=bind_ip, local_port=local_port, timeout=timeout, dnet=dnet, dadr=dadr,
    )


def who_has(
    *,
    obj_type: int | None = None,
    instance: int | None = None,
    obj_name: str | None = None,
    broadcast_ip: str = "255.255.255.255",
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    port: int = 0,
    timeout: float = 2.0,
) -> list[dict]:
    npdu_bytes = build_who_has(obj_type=obj_type, instance=instance, obj_name=obj_name)
    found: list[dict] = []
    with _open_udp(bind_ip, port, broadcast=True) as sock:
        sock.sendto(encode_broadcast_npdu(npdu_bytes), (broadcast_ip, target_port))
        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            sock.settimeout(min(0.25, rem))
            try:
                data, (src_ip, src_port) = sock.recvfrom(2048)
            except TimeoutError:
                continue
            pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
            if pkt is None or not pkt.bvlc_ok or not pkt.npdu:
                continue
            npdu = bacnet.parse_npdu(pkt.npdu)
            if npdu is None or npdu.network_message is not None:
                continue
            apdu = bacnet.parse_apdu(npdu.payload)
            if apdu is None or apdu.pdu_type != bacnet.PDU_UNCONFIRMED or apdu.service != 1:
                continue
            ih = parse_i_have(apdu.body)
            if ih:
                ih["ip"] = pkt.orig_ip or src_ip
                ih["port"] = pkt.orig_port or src_port
                found.append(ih)
    return found


def time_sync(
    target_ip: str = "255.255.255.255",
    *,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    utc: bool = False,
) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc if utc else None)
    dow = now.isoweekday()
    npdu_bytes = build_time_sync(
        now.year, now.month, now.day, dow,
        now.hour, now.minute, now.second, now.microsecond // 10000,
        utc=utc,
    )
    with _open_udp(bind_ip, 0, broadcast=True) as sock:
        sock.sendto(encode_broadcast_npdu(npdu_bytes), (target_ip, target_port))
    return {"ok": True, "target": f"{target_ip}:{target_port}", "utc": utc, "iso": now.isoformat()}


def poll_point(
    target_ip: str,
    obj_type: int,
    instance: int,
    prop_id: int = PROP_PRESENT_VALUE,
    *,
    count: int = 5,
    interval_s: float = 1.0,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 2.0,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> dict:
    samples: list[dict] = []
    rtts: list[float] = []
    timeouts = 0
    for idx in range(count):
        t0 = time.monotonic()
        try:
            res = read_property(
                target_ip, obj_type, instance, prop_id,
                target_port=target_port, bind_ip=bind_ip, timeout=timeout,
                dnet=dnet, dadr=dadr, invoke_id=(idx % 250) + 1,
            )
            rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
            rtts.append(rtt_ms)
            samples.append({"seq": idx + 1, "ok": res.get("ok"), "value": res.get("value"), "rtt_ms": rtt_ms})
        except TimeoutError:
            timeouts += 1
            samples.append({"seq": idx + 1, "ok": False, "error": "timeout", "rtt_ms": None})
        if idx + 1 < count and interval_s > 0:
            time.sleep(interval_s)
    rtts_sorted = sorted(rtts)
    return {
        "target": f"{target_ip}:{target_port}",
        "count": count,
        "timeouts": timeouts,
        "rtt_ms": {
            "min": rtts_sorted[0] if rtts_sorted else None,
            "mean": round(sum(rtts_sorted) / len(rtts_sorted), 2) if rtts_sorted else None,
            "max": rtts_sorted[-1] if rtts_sorted else None,
        },
        "samples": samples,
    }


def discover_routers(
    bind_ip: str = "0.0.0.0",
    port: int = 0,
    broadcast_ip: str = "255.255.255.255",
    target_port: int = DEFAULT_BIP_PORT,
    timeout: float = 2.0,
) -> list[dict]:
    """Send Who-Is-Router-To-Network and collect I-Am-Router-To-Network replies."""
    routers: dict[tuple[str, int], set[int]] = {}
    with _open_udp(bind_ip, port, broadcast=True) as sock:
        sock.sendto(encode_broadcast_npdu(bacnet.build_who_is_router()), (broadcast_ip, target_port))
        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            sock.settimeout(min(0.25, rem))
            try:
                data, (src_ip, src_port) = sock.recvfrom(2048)
            except TimeoutError:
                continue
            pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
            if pkt is None or not pkt.bvlc_ok or not pkt.npdu:
                continue
            npdu = bacnet.parse_npdu(pkt.npdu)
            if npdu is None or npdu.network_message != 1:
                continue
            nets = bacnet.parse_i_am_router(npdu.payload)
            key = (pkt.orig_ip or src_ip, pkt.orig_port or src_port)
            routers.setdefault(key, set()).update(nets)
    return [
        {"ip": ip, "port": p, "networks": sorted(nets)}
        for (ip, p), nets in sorted(routers.items())
    ]


def subscribe_cov(
    target_ip: str,
    obj_type: int,
    instance: int,
    *,
    process_id: int = 1,
    confirmed: bool = False,
    lifetime_s: int = 300,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    local_port: int = 0,
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 4,
) -> dict:
    npdu = build_subscribe_cov(
        invoke_id, process_id, obj_type, instance,
        confirmed=confirmed, lifetime_s=lifetime_s, dnet=dnet, dadr=dadr,
    )
    return _send_confirmed(
        target_ip, target_port, npdu, invoke_id,
        bind_ip=bind_ip, local_port=local_port, timeout=timeout, dnet=dnet, dadr=dadr,
    )


def inspect_object(
    target_ip: str,
    obj_type: int,
    instance: int,
    *,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> dict:
    """Read full YABE/Siemens-style property set, units, state labels, status flags, and priority array."""
    prop_ids = [
        PROP_OBJECT_NAME,
        PROP_DESCRIPTION,
        PROP_PRESENT_VALUE,
        PROP_STATUS_FLAGS,
        PROP_EVENT_STATE,
        PROP_OUT_OF_SERVICE,
        PROP_UNITS,
        PROP_RELIABILITY,
        PROP_RELINQUISH_DEFAULT,
        PROP_PRIORITY_ARRAY,
    ]
    if obj_type in BINARY_TYPES:
        prop_ids.extend([PROP_ACTIVE_TEXT, PROP_INACTIVE_TEXT])
    elif obj_type == OBJ_MULTI_STATE_VALUE or obj_type in (13, 14):
        prop_ids.append(PROP_STATE_TEXT)

    props_raw: dict[int, object] = {}
    try:
        rpm = read_property_multiple(
            target_ip, [(obj_type, instance, prop_ids)],
            target_port=target_port, bind_ip=bind_ip, timeout=timeout, dnet=dnet, dadr=dadr,
        )
        if rpm.get("ok") and rpm.get("objects"):
            for p in rpm["objects"][0].get("properties", []):
                if "value" in p:
                    props_raw[int(p["property"])] = p["value"]
    except (TimeoutError, OSError, ValueError):
        pass

    if not props_raw:
        with _open_udp(bind_ip, 0) as sock:
            for idx, pid in enumerate(prop_ids, start=1):
                try:
                    npdu = build_read_property(idx, obj_type, instance, pid, dnet=dnet, dadr=dadr)
                    rp = _send_confirmed_on_sock(
                        sock, target_ip, target_port, npdu, idx,
                        timeout=min(timeout, 1.5), retries=0, dnet=dnet, dadr=dadr,
                    )
                    if rp.get("ok") and "value" in rp:
                        props_raw[pid] = rp["value"]
                except (TimeoutError, OSError):
                    continue

    units_id = props_raw.get(PROP_UNITS)
    unit_name = bacnet.ENGINEERING_UNITS.get(units_id) if isinstance(units_id, int) else None
    pv = props_raw.get(PROP_PRESENT_VALUE)
    display_value = _format_display_value(obj_type, pv, unit_name, props_raw)

    sf_raw = props_raw.get(PROP_STATUS_FLAGS)
    status_flags = None
    if isinstance(sf_raw, list) and len(sf_raw) >= 4:
        status_flags = {
            "in_alarm": bool(sf_raw[0]),
            "fault": bool(sf_raw[1]),
            "overridden": bool(sf_raw[2]),
            "out_of_service": bool(sf_raw[3]),
        }

    pa_raw = props_raw.get(PROP_PRIORITY_ARRAY)
    priority_array: list | None = None
    active_priority: int | None = None
    if isinstance(pa_raw, list):
        priority_array = (pa_raw + [None] * 16)[:16]
        for i, v in enumerate(priority_array, start=1):
            if v is not None:
                active_priority = i
                break

    prop_rows = [
        {
            "id": pid,
            "name": PROPERTIES.get(pid, f"property-{pid}"),
            "value": val,
        }
        for pid, val in sorted(props_raw.items())
    ]

    return {
        "ip": target_ip,
        "port": target_port,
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
        "properties": prop_rows,
    }


def _format_display_value(obj_type: int, pv: object, unit_name: str | None, props_raw: dict[int, object]) -> str:
    if pv is None:
        return "-"
    if obj_type in BINARY_TYPES:
        active_t = props_raw.get(PROP_ACTIVE_TEXT)
        inactive_t = props_raw.get(PROP_INACTIVE_TEXT)
        if pv in (1, True) and active_t:
            return f"{active_t} (1)"
        if pv in (0, False) and inactive_t:
            return f"{inactive_t} (0)"
        return str(pv)
    if obj_type == OBJ_MULTI_STATE_VALUE or obj_type in (13, 14):
        st_list = props_raw.get(PROP_STATE_TEXT)
        if isinstance(st_list, list) and isinstance(pv, int) and 1 <= pv <= len(st_list):
            return f"{st_list[pv - 1]} ({pv})"
        return str(pv)
    return f"{pv} {unit_name}" if unit_name else str(pv)


def snapshot_controller(
    target_ip: str,
    *,
    device_instance: int | None = None,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> dict:
    """Capture a baseline snapshot of all points and writable defaults/priorities on a controller."""
    walked = walk_device(
        target_ip, device_instance=device_instance, target_port=target_port,
        bind_ip=bind_ip, timeout=timeout, dnet=dnet, dadr=dadr,
    )
    points: list[dict] = []
    for obj in walked.get("objects") or []:
        ot = int(obj["obj_type"])
        inst = int(obj["instance"])
        if ot in WRITABLE_OBJECT_TYPES:
            insp = inspect_object(
                target_ip, ot, inst, target_port=target_port,
                bind_ip=bind_ip, timeout=timeout, dnet=dnet, dadr=dadr,
            )
            points.append({
                "obj_type": ot,
                "type_name": obj["type_name"],
                "instance": inst,
                "name": insp.get("name") or obj.get("name"),
                "present_value": insp.get("present_value"),
                "relinquish_default": insp.get("relinquish_default"),
                "out_of_service": insp.get("out_of_service"),
                "active_priority": insp.get("active_priority"),
            })
        else:
            points.append({
                "obj_type": ot,
                "type_name": obj["type_name"],
                "instance": inst,
                "name": obj.get("name"),
                "present_value": obj.get("present_value"),
                "relinquish_default": None,
                "out_of_service": None,
                "active_priority": None,
            })
    return {
        "device_instance": walked["instance"],
        "name": walked.get("name"),
        "ip": target_ip,
        "port": target_port,
        "captured_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "points": points,
        "complete": walked["complete"],
        "warnings": walked["warnings"],
    }


def auto_broadcast_targets() -> list[dict]:
    """Return directed subnet broadcast addresses from local NICs plus 255.255.255.255."""
    from ..doctor import list_network_interfaces

    targets: list[dict] = []
    seen: set[str] = set()
    for iface in list_network_interfaces():
        bcast = str(iface.get("broadcast") or "").strip()
        if bcast and bcast not in seen and not iface.get("apipa"):
            seen.add(bcast)
            targets.append({
                "adapter": iface.get("adapter", "NIC"),
                "ip": iface.get("ip", ""),
                "broadcast": bcast,
                "cidr": iface.get("cidr", ""),
            })
    if "255.255.255.255" not in seen:
        targets.append({
            "adapter": "Global",
            "ip": "0.0.0.0",
            "broadcast": "255.255.255.255",
            "cidr": "",
        })
    return targets


def write_property_multiple(
    target_ip: str,
    writes: list[tuple],
    *,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    """Send WritePropertyMultiple for a list of (obj_type, instance, prop_id, value, value_type, priority)."""
    npdu = build_write_property_multiple(writes, invoke_id=invoke_id, dnet=dnet, dadr=dadr)
    with _open_udp(bind_ip, 0) as sock:
        return _send_confirmed_on_sock(
            sock, target_ip, target_port, npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr
        )


def read_range(
    target_ip: str,
    obj_type: int,
    instance: int,
    prop_id: int = 131,
    *,
    start: int = 1,
    count: int = 10,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    """Send ReadRange for TrendLog/buffer objects."""
    npdu = build_read_range(obj_type, instance, prop_id, invoke_id=invoke_id, by_position=(start, count), dnet=dnet, dadr=dadr)
    with _open_udp(bind_ip, 0) as sock:
        apdu, src = _request_apdu(
            sock, target_ip, target_port, npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr
        )
    if apdu.pdu_type == bacnet.PDU_COMPLEX_ACK:
        return {"ok": True, **decode_read_range_ack(apdu.body)}
    return decode_client_response(apdu, src) or {"ok": False, "error": "unexpected response"}


def get_alarms(
    target_ip: str,
    *,
    use_summary: bool = False,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    """Query active alarms via GetEventInformation (default) or GetAlarmSummary."""
    npdu = (
        build_get_alarm_summary(invoke_id=invoke_id, dnet=dnet, dadr=dadr)
        if use_summary
        else build_get_event_information(invoke_id=invoke_id, dnet=dnet, dadr=dadr)
    )
    with _open_udp(bind_ip, 0) as sock:
        apdu, src = _request_apdu(
            sock, target_ip, target_port, npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr
        )
    if apdu.pdu_type == bacnet.PDU_COMPLEX_ACK:
        return {"ok": True, "alarms": decode_event_summary(apdu.body)}
    return decode_client_response(apdu, src) or {"ok": False, "error": "unexpected response"}


def acknowledge_alarm(
    target_ip: str,
    obj_type: int,
    instance: int,
    event_state: int,
    source_name: str,
    *,
    proc_id: int = 1,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    """Send AcknowledgeAlarm confirmed service."""
    npdu = build_acknowledge_alarm(proc_id, obj_type, instance, event_state, source_name, invoke_id=invoke_id, dnet=dnet, dadr=dadr)
    with _open_udp(bind_ip, 0) as sock:
        return _send_confirmed_on_sock(sock, target_ip, target_port, npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr)


def reinitialize_device(
    target_ip: str,
    state: int,
    *,
    password: str | None = None,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    """Send ReinitializeDevice (0=coldstart, 1=warmstart, etc.)."""
    npdu = build_reinitialize_device(state, invoke_id=invoke_id, password=password, dnet=dnet, dadr=dadr)
    with _open_udp(bind_ip, 0) as sock:
        return _send_confirmed_on_sock(sock, target_ip, target_port, npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr)


def device_communication_control(
    target_ip: str,
    enable_disable: int,
    *,
    time_duration: int | None = None,
    password: str | None = None,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    invoke_id: int = 1,
) -> dict:
    """Send DeviceCommunicationControl (0=enable, 1=disable, 2=disable-initiation)."""
    npdu = build_device_comm_control(
        enable_disable, invoke_id=invoke_id, time_duration=time_duration, password=password, dnet=dnet, dadr=dadr
    )
    with _open_udp(bind_ip, 0) as sock:
        return _send_confirmed_on_sock(sock, target_ip, target_port, npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr)


def write_bdt(
    bbmd_ip: str,
    entries: list[dict],
    *,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
) -> dict:
    """Write a Broadcast Distribution Table to a BBMD and wait for BVLC-Result."""
    with _open_udp(bind_ip, 0) as sock:
        sock.sendto(encode_write_bdt(entries), (bbmd_ip, target_port))
        sock.settimeout(timeout)
        data, (src_ip, src_port) = sock.recvfrom(2048)
        pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
        if pkt and pkt.bvlc_function == BVLC_RESULT and pkt.bvlc_detail:
            rc = pkt.bvlc_detail.get("result_code", -1)
            return {"ok": rc == 0, "result_code": rc, "result_name": pkt.bvlc_detail.get("result_name", "")}
        return {"ok": False, "error": "unexpected BVLC reply"}


def delete_fdt_entry(
    bbmd_ip: str,
    entry_ip: str,
    entry_port: int = DEFAULT_BIP_PORT,
    *,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
) -> dict:
    """Delete a Foreign Device Table entry on a BBMD and wait for BVLC-Result."""
    with _open_udp(bind_ip, 0) as sock:
        sock.sendto(encode_delete_fdt_entry(entry_ip, entry_port), (bbmd_ip, target_port))
        sock.settimeout(timeout)
        data, (src_ip, src_port) = sock.recvfrom(2048)
        pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
        if pkt and pkt.bvlc_function == BVLC_RESULT and pkt.bvlc_detail:
            rc = pkt.bvlc_detail.get("result_code", -1)
            return {"ok": rc == 0, "result_code": rc, "result_name": pkt.bvlc_detail.get("result_name", "")}
        return {"ok": False, "error": "unexpected BVLC reply"}


def stream_cov(
    target_ip: str,
    obj_type: int,
    instance: int,
    *,
    duration_s: float = 30.0,
    lifetime_s: int = 300,
    confirmed: bool = False,
    process_id: int = 1,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    on_event=None,
) -> list[dict]:
    """SubscribeCOV, stream incoming notifications with auto-renewal, then unsubscribe.

    Raises ValueError if the device refuses the subscription (or a renewal) and
    TimeoutError if it stops answering renewals, so silence always means "no change".
    """
    events: list[dict] = []
    invoke_id = 1
    with _open_udp(bind_ip, 0) as sock:
        sub_npdu = build_subscribe_cov(
            invoke_id, process_id, obj_type, instance,
            confirmed=confirmed, lifetime_s=lifetime_s, dnet=dnet, dadr=dadr,
        )
        res = _send_confirmed_on_sock(
            sock, target_ip, target_port, sub_npdu, invoke_id, timeout=timeout, dnet=dnet, dadr=dadr
        )
        if not res.get("ok"):
            raise ValueError(f"{target_ip}:{target_port} refused SubscribeCOV: {res.get('error')}")
        peer = (socket.gethostbyname(target_ip), target_port)
        renew_deadline: float | None = None  # set while a renewal is unanswered
        renew_tries = 0
        next_renew = time.monotonic() + max(5.0, lifetime_s * 0.8)
        end_at = time.monotonic() + duration_s
        try:
            while time.monotonic() < end_at:
                now = time.monotonic()
                if renew_deadline is not None and now >= renew_deadline:
                    if renew_tries >= 3:
                        raise TimeoutError(f"{target_ip}:{target_port} stopped answering SubscribeCOV renewals")
                    next_renew = now
                if now >= next_renew:
                    invoke_id = (invoke_id % 250) + 1
                    renew_npdu = build_subscribe_cov(
                        invoke_id, process_id, obj_type, instance,
                        confirmed=confirmed, lifetime_s=lifetime_s, dnet=dnet, dadr=dadr,
                    )
                    sock.sendto(encode_unicast_npdu(renew_npdu), (target_ip, target_port))
                    renew_deadline = now + timeout
                    renew_tries += 1
                    next_renew = now + max(5.0, lifetime_s * 0.8)
                sock.settimeout(min(0.25, max(0.05, end_at - now)))
                try:
                    data, (src_ip, src_port) = sock.recvfrom(4096)
                except TimeoutError:
                    continue
                pkt = decode_bvlc(data, src_ip=src_ip, src_port=src_port)
                if pkt is None or not pkt.bvlc_ok or not pkt.npdu:
                    continue
                npdu = bacnet.parse_npdu(pkt.npdu)
                if npdu is None or npdu.network_message is not None:
                    continue
                apdu = bacnet.parse_apdu(npdu.payload)
                if apdu is None:
                    continue
                if (
                    renew_deadline is not None
                    and (src_ip, src_port) == peer
                    and apdu.pdu_type in bacnet.RESPONSE_PDUS
                    and apdu.invoke_id == invoke_id
                ):
                    renew = decode_client_response(apdu, src_ip) or {}
                    if not renew.get("ok"):
                        raise ValueError(f"{target_ip}:{target_port} refused SubscribeCOV renewal: {renew.get('error')}")
                    renew_deadline = None
                    renew_tries = 0
                    continue
                is_unconf_cov = apdu.pdu_type == bacnet.PDU_UNCONFIRMED and apdu.service == 2
                is_conf_cov = apdu.pdu_type == bacnet.PDU_CONFIRMED and apdu.service == 1
                if is_unconf_cov or is_conf_cov:
                    ev = decode_cov_notification(apdu.body)
                    ev["src_ip"] = src_ip
                    ev["ts_iso"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
                    events.append(ev)
                    if is_conf_cov and apdu.invoke_id is not None:
                        ack = bacnet.build_npdu(
                            bytes([0x20, apdu.invoke_id & 0xFF, 1]), dnet=npdu.snet, dadr=npdu.sadr or b""
                        )
                        sock.sendto(encode_unicast_npdu(ack), (src_ip, src_port))
                    if on_event is not None:
                        on_event(ev)
        finally:
            try:
                invoke_id = (invoke_id % 250) + 1
                unsub_npdu = build_subscribe_cov(
                    invoke_id, process_id, obj_type, instance,
                    confirmed=confirmed, lifetime_s=0, dnet=dnet, dadr=dadr,
                )
                sock.sendto(encode_unicast_npdu(unsub_npdu), (target_ip, target_port))
            except OSError:
                pass
    return events


def poll_log(
    target_ip: str,
    points: list[tuple[int, int, int]],
    out_path: str,
    *,
    interval_s: float = 5.0,
    count: int | None = None,
    fmt: str = "csv",
    max_rows: int = 50000,
    target_port: int = DEFAULT_BIP_PORT,
    bind_ip: str = "0.0.0.0",
    timeout: float = 3.0,
    dnet: int | None = None,
    dadr: bytes = b"",
    read_fn=None,
    sleep_fn=None,
) -> int:
    """Continuous headless trend logger writing CSV or JSONL with row-based rotation."""
    import json
    from pathlib import Path

    do_read = read_fn or read_property
    do_sleep = sleep_fn or time.sleep
    base = Path(out_path)
    part = 0
    rows_in_file = 0
    total_rows = 0

    def _cur_path() -> Path:
        if part == 0:
            return base
        return base.with_name(f"{base.stem}.{part}{base.suffix}")

    def _open_file():
        p = _cur_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        is_new = not p.exists() or p.stat().st_size == 0
        fh = p.open("a", encoding="utf-8", newline="")
        if fmt == "csv" and is_new:
            headers = ["ts_iso"] + [f"{OBJECT_TYPE_NAMES.get(ot, ot)}_{inst}_p{pid}" for ot, inst, pid in points]
            fh.write(",".join(headers) + "\n")
        return fh

    fh = _open_file()
    try:
        iteration = 0
        while count is None or iteration < count:
            if max_rows > 0 and rows_in_file >= max_rows:
                fh.close()
                part += 1
                rows_in_file = 0
                fh = _open_file()
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            vals: list[object] = []
            row_dict: dict[str, object] = {"ts_iso": ts}
            for ot, inst, pid in points:
                key = f"{OBJECT_TYPE_NAMES.get(ot, ot)}_{inst}_p{pid}"
                try:
                    res = do_read(target_ip, ot, inst, pid, target_port=target_port, bind_ip=bind_ip, timeout=timeout, dnet=dnet, dadr=dadr)
                    val = res.get("value") if res.get("ok") else None
                except Exception:
                    val = None
                vals.append(val)
                row_dict[key] = val
            if fmt == "jsonl":
                fh.write(json.dumps(row_dict) + "\n")
            else:
                fh.write(",".join([ts] + ["" if v is None else str(v) for v in vals]) + "\n")
            fh.flush()
            rows_in_file += 1
            total_rows += 1
            iteration += 1
            if count is None or iteration < count:
                do_sleep(interval_s)
    finally:
        fh.close()
    return total_rows
