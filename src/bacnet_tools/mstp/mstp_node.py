"""Pure, deterministic BACnet MS/TP Master Node state machine (ASHRAE 135 Clause 9).

Domain module: no I/O, no clocks, no randomness. All timestamps `now_ns` are passed in
explicitly, and outgoing wire frames are returned as `bytes` for the I/O adapter to send.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from .. import bacnet
from ..device import (
    VirtualDevice,
    build_read_property,
    build_read_property_multiple,
    build_who_is,
    decode_client_response,
)
from ..device import (
    build_write_property as _build_write_property,
)
from .frames import (
    BACNET_DATA_TYPES,
    BROADCAST,
    DATA_EXPECTING_REPLY,
    DATA_NOT_EXPECTING_REPLY,
    EXPECTING_REPLY,
    EXTENDED_DATA_EXPECTING_REPLY,
    EXTENDED_DATA_NOT_EXPECTING_REPLY,
    MAX_DATA_LEN,
    NOT_EXPECTING_REPLY,
    POLL_FOR_MASTER,
    REPLY_POSTPONED,
    REPLY_TO_POLL_FOR_MASTER,
    TEST_REQUEST,
    TEST_RESPONSE,
    TOKEN,
    MstpFrame,
    build_frame,
)


@dataclass(frozen=True)
class MstpNodeConfig:
    ts: int = 120
    max_master: int = 127
    max_info_frames: int = 4
    npoll: int = 50
    t_no_token_ns: int = 500_000_000
    t_slot_ns: int = 10_000_000
    t_usage_timeout_ns: int = 50_000_000
    t_reply_timeout_ns: int = 255_000_000
    auto_claim_token: bool = True
    reply_mode: str = "immediate"  # "immediate" or "postponed"

    def __post_init__(self) -> None:
        if not 0 <= self.ts <= 127:
            raise ValueError(f"MS/TP master TS must be 0..127, got {self.ts}")
        if not self.ts <= self.max_master <= 127:
            raise ValueError(f"max_master must be {self.ts}..127, got {self.max_master}")
        if self.reply_mode not in ("immediate", "postponed"):
            raise ValueError(f"reply_mode must be 'immediate' or 'postponed', got {self.reply_mode}")


@dataclass(frozen=True)
class OutboundItem:
    frame_type: int
    dst: int
    data: bytes
    meta: dict | None = None


class MstpMasterNode:
    def __init__(self, config: MstpNodeConfig, device: VirtualDevice, start_ns: int = 0):
        self.cfg = config
        self.device = device
        self.ts = config.ts
        self.ns = config.ts
        self.ps = config.ts
        self.state = "IDLE"
        self.sole_master = True
        self.token_count = 0
        self.retry_count = 0
        self.frame_count = 0
        self.last_bus_activity_ns = start_ns
        self.state_entered_ns = start_ns
        self._last_pfm_ns = start_ns

        self.tx_queue: deque[OutboundItem] = deque()
        self._next_invoke_id = 1
        self._pending_requests: dict[int, dict] = {}
        self.responses: deque[dict] = deque(maxlen=200)
        self.discovered_devices: dict[int, dict] = {}

    def _next_station_after(self, mac: int) -> int:
        nxt = (mac + 1) % (self.cfg.max_master + 1)
        return (nxt + 1) % (self.cfg.max_master + 1) if nxt == self.ts else nxt

    def _alloc_invoke_id(self) -> int:
        iid = self._next_invoke_id
        self._next_invoke_id = (self._next_invoke_id + 1) & 0xFF
        if self._next_invoke_id == 0:
            self._next_invoke_id = 1
        return iid

    def queue_frame(self, frame_type: int, dst: int, data: bytes = b"", meta: dict | None = None) -> None:
        self.tx_queue.append(OutboundItem(frame_type, dst, data, meta))

    def send_who_is(self, low: int | None = None, high: int | None = None) -> None:
        self.queue_frame(DATA_NOT_EXPECTING_REPLY, BROADCAST, build_who_is(low, high), {"service": "Who-Is"})

    def send_read_property(
        self, dst: int, obj_type: int, instance: int, prop_id: int = 85, array_index: int | None = None
    ) -> int:
        iid = self._alloc_invoke_id()
        meta = {"invoke_id": iid, "service": "ReadProperty", "dst": dst, "obj_type": obj_type, "instance": instance, "prop_id": prop_id}
        self._pending_requests[iid] = meta
        self.queue_frame(DATA_EXPECTING_REPLY, dst, build_read_property(iid, obj_type, instance, prop_id, array_index, segmented=False), meta)
        return iid

    def send_read_property_multiple(self, dst: int, specs: list) -> int:
        iid = self._alloc_invoke_id()
        meta = {"invoke_id": iid, "service": "ReadPropertyMultiple", "dst": dst}
        self._pending_requests[iid] = meta
        self.queue_frame(DATA_EXPECTING_REPLY, dst, build_read_property_multiple(iid, specs, segmented=False), meta)
        return iid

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
        iid = self._alloc_invoke_id()
        meta = {"invoke_id": iid, "service": "WriteProperty", "dst": dst, "obj_type": obj_type, "instance": instance, "prop_id": prop_id}
        self._pending_requests[iid] = meta
        payload = _build_write_property(iid, obj_type, instance, prop_id, value, value_type, priority)
        self.queue_frame(DATA_EXPECTING_REPLY, dst, payload, meta)
        return iid

    def _emit(self, ftype: int, dst: int, data: bytes = b"") -> bytes:
        if len(data) > MAX_DATA_LEN:  # larger NPDUs travel in the matching extended frame type
            ftype = {
                DATA_EXPECTING_REPLY: EXTENDED_DATA_EXPECTING_REPLY,
                DATA_NOT_EXPECTING_REPLY: EXTENDED_DATA_NOT_EXPECTING_REPLY,
            }.get(ftype, ftype)
        return build_frame(ftype, dst, self.ts, data)

    def note_activity(self, now_ns: int) -> None:
        """Octets are arriving: restart the silence timers so a long frame is not talked over."""
        self.last_bus_activity_ns = now_ns
        self.state_entered_ns = now_ns

    def _enter(self, state: str, now_ns: int) -> None:
        self.state = state
        self.state_entered_ns = now_ns

    def _observe_bus_apdu(self, frame: MstpFrame, now_ns: int) -> None:
        if frame.frame_type not in BACNET_DATA_TYPES or not frame.data:
            return
        npdu = bacnet.parse_npdu(frame.data)
        if npdu is None or npdu.network_message is not None:
            return
        apdu = bacnet.parse_apdu(npdu.payload)
        if apdu is None:
            return
        if apdu.pdu_type == bacnet.PDU_UNCONFIRMED and apdu.service == 0:  # I-Am
            iam = bacnet.parse_i_am(apdu.body)
            if iam is not None:
                self.discovered_devices[frame.src] = {
                    "mac": frame.src,
                    "instance": iam["instance"],
                    "vendor_id": iam["vendor_id"],
                    "vendor": bacnet.VENDOR_NAMES.get(iam["vendor_id"], f"Vendor-{iam['vendor_id']}"),
                    "max_apdu": iam["max_apdu"],
                }
        if frame.dst == self.ts and apdu.pdu_type in bacnet.RESPONSE_PDUS:
            resp = decode_client_response(apdu, frame.src)
            if resp is not None:
                req = self._pending_requests.pop(apdu.invoke_id, None) if apdu.invoke_id is not None else None
                if req:
                    resp["request"] = req
                resp["ts_ns"] = now_ns
                self.responses.append(resp)

    def _use_token(self, now_ns: int) -> list[bytes]:
        out: list[bytes] = []
        while self.tx_queue and self.frame_count < self.cfg.max_info_frames:
            item = self.tx_queue.popleft()
            out.append(self._emit(item.frame_type, item.dst, item.data))
            self.frame_count += 1
            self.last_bus_activity_ns = now_ns
            if item.frame_type == DATA_EXPECTING_REPLY and item.dst != BROADCAST:
                self._enter("WAIT_FOR_REPLY", now_ns)
                return out
        return out + self._done_with_token(now_ns)

    def _done_with_token(self, now_ns: int) -> list[bytes]:
        if self.sole_master or self.token_count >= self.cfg.npoll:
            self.token_count = 0
            self.ps = self._next_station_after(self.ps if not self.sole_master else self.ts)
            if self.ps == self.ns:
                self.ps = self._next_station_after(self.ps)
            if self.ps != self.ts:
                self._enter("POLL_FOR_MASTER", now_ns)
                self._last_pfm_ns = now_ns
                self.last_bus_activity_ns = now_ns
                return [self._emit(POLL_FOR_MASTER, self.ps)]
        if self.ns != self.ts:
            self.token_count += 1
            self.retry_count = 0
            self._enter("PASS_TOKEN", now_ns)
            self.last_bus_activity_ns = now_ns
            return [self._emit(TOKEN, self.ns)]
        self._enter("IDLE", now_ns)
        return []

    def on_frame(self, frame: MstpFrame, now_ns: int) -> list[bytes]:
        """Process one received MS/TP frame and return any immediate wire frames to transmit."""
        if not frame.header_crc_ok:
            return []
        if frame.length > 0 and not frame.data_crc_ok:
            return []

        self.last_bus_activity_ns = now_ns
        self._observe_bus_apdu(frame, now_ns)

        # If we were waiting for NS to use the token, any valid frame means it's alive.
        if self.state == "PASS_TOKEN":
            self._enter("IDLE", now_ns)

        if self.state == "POLL_FOR_MASTER":
            if frame.frame_type == REPLY_TO_POLL_FOR_MASTER and frame.dst == self.ts:
                self.ns = frame.src
                self.sole_master = False
                self.retry_count = 0
                self._enter("PASS_TOKEN", now_ns)
                return [self._emit(TOKEN, self.ns)]
            if frame.src != self.ts:
                # Another node is using the bus too. Drop the token, or two nodes that claimed it together poll forever.
                self._enter("IDLE", now_ns)
            return []

        if self.state == "WAIT_FOR_REPLY":
            if frame.dst == self.ts and frame.frame_type in NOT_EXPECTING_REPLY | {REPLY_POSTPONED}:
                return self._use_token(now_ns)
            return []

        # IDLE / normal frame handling
        if frame.frame_type == TOKEN and frame.dst == self.ts:
            self.frame_count = 0
            self.sole_master = self.ns == self.ts
            self._enter("USE_TOKEN", now_ns)
            return self._use_token(now_ns)

        if frame.frame_type == POLL_FOR_MASTER and frame.dst == self.ts:
            return [self._emit(REPLY_TO_POLL_FOR_MASTER, frame.src)]

        if frame.frame_type == TEST_REQUEST and frame.dst == self.ts:
            return [self._emit(TEST_RESPONSE, frame.src, frame.data)]

        if frame.frame_type in BACNET_DATA_TYPES and frame.dst in (self.ts, BROADCAST):
            npdu = bacnet.parse_npdu(frame.data)
            if npdu is not None:
                apdu = bacnet.parse_apdu(npdu.payload)
                if apdu is not None:
                    reply = self.device.handle_npdu_apdu(npdu, apdu, frame.src)
                    if reply is not None:
                        rtype, rdst, rdata = reply
                        if frame.frame_type in EXPECTING_REPLY and frame.dst == self.ts:
                            if self.cfg.reply_mode == "postponed":
                                self.queue_frame(rtype, rdst, rdata)
                                return [self._emit(REPLY_POSTPONED, frame.src)]
                            return [self._emit(rtype, rdst, rdata)]
                        # Unconfirmed (e.g. Who-Is -> I-Am) is queued for our next token turn
                        self.queue_frame(rtype, rdst, rdata)

        return []

    def tick(self, now_ns: int) -> list[bytes]:
        """Advance internal MS/TP timers and return any frames to transmit."""
        if self.state == "IDLE":
            if self.cfg.auto_claim_token:
                no_token_wait = self.cfg.t_no_token_ns + self.ts * self.cfg.t_slot_ns
                if now_ns - self.last_bus_activity_ns >= no_token_wait:
                    self.ns = self.ts
                    self.sole_master = True
                    self.ps = self._next_station_after(self.ts)
                    self._enter("POLL_FOR_MASTER", now_ns)
                    self._last_pfm_ns = now_ns
                    self.last_bus_activity_ns = now_ns
                    return [self._emit(POLL_FOR_MASTER, self.ps)]
            return []

        if self.state == "WAIT_FOR_REPLY":
            if now_ns - self.state_entered_ns >= self.cfg.t_reply_timeout_ns:
                return self._use_token(now_ns)
            return []

        if self.state == "PASS_TOKEN":
            if now_ns - self.state_entered_ns >= self.cfg.t_usage_timeout_ns:
                if self.retry_count < 1:
                    self.retry_count += 1
                    self._enter("PASS_TOKEN", now_ns)
                    self.last_bus_activity_ns = now_ns
                    return [self._emit(TOKEN, self.ns)]
                # NS did not pick up the token; search for next live master
                self.ps = self._next_station_after(self.ns)
                self.ns = self.ts
                self.sole_master = True
                self._enter("POLL_FOR_MASTER", now_ns)
                self._last_pfm_ns = now_ns
                self.last_bus_activity_ns = now_ns
                return [self._emit(POLL_FOR_MASTER, self.ps)]
            return []

        if self.state == "POLL_FOR_MASTER":
            if now_ns - self.state_entered_ns >= self.cfg.t_usage_timeout_ns:
                if self.ns != self.ts and not self.sole_master:
                    # Periodic PFM found nobody at ps; pass token to known NS
                    self.retry_count = 0
                    self._enter("PASS_TOKEN", now_ns)
                    self.last_bus_activity_ns = now_ns
                    return [self._emit(TOKEN, self.ns)]
                # Still sole master: advance ps
                nxt = self._next_station_after(self.ps)
                self.ps = nxt
                # If we have queued frames (e.g. Who-Is) as sole master, send them on our turn
                if self.tx_queue:
                    self.frame_count = 0
                    self._enter("USE_TOKEN", now_ns)
                    return self._use_token(now_ns)
                self._enter("POLL_FOR_MASTER", now_ns)
                self._last_pfm_ns = now_ns
                self.last_bus_activity_ns = now_ns
                return [self._emit(POLL_FOR_MASTER, self.ps)]
            return []

        return []

    def status(self) -> dict:
        return {
            "ts": self.ts,
            "ns": self.ns,
            "ps": self.ps,
            "state": self.state,
            "sole_master": self.sole_master,
            "token_count": self.token_count,
            "queue_len": len(self.tx_queue),
            "instance": self.device.instance,
            "name": self.device.name,
            "vendor_id": self.device.vendor_id,
            "reply_mode": self.cfg.reply_mode,
            "points": self.device.points_list(),
            "discovered_devices": [self.discovered_devices[k] for k in sorted(self.discovered_devices)],
            "responses": list(self.responses)[-50:],
        }
