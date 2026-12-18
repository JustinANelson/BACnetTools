"""Pure virtual BACnet device model, dummy points, and APDU service handler.

Domain module: no I/O, no clocks, no randomness.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from . import bacnet
from .mstp.frames import BROADCAST, DATA_NOT_EXPECTING_REPLY

# BACnet object types
OBJ_ANALOG_INPUT = 0
OBJ_ANALOG_OUTPUT = 1
OBJ_ANALOG_VALUE = 2
OBJ_BINARY_INPUT = 3
OBJ_BINARY_OUTPUT = 4
OBJ_BINARY_VALUE = 5
OBJ_DEVICE = 8
OBJ_MULTI_STATE_VALUE = 19

OBJECT_TYPE_NAMES = {
    OBJ_ANALOG_INPUT: "analog-input",
    OBJ_ANALOG_OUTPUT: "analog-output",
    OBJ_ANALOG_VALUE: "analog-value",
    OBJ_BINARY_INPUT: "binary-input",
    OBJ_BINARY_OUTPUT: "binary-output",
    OBJ_BINARY_VALUE: "binary-value",
    OBJ_DEVICE: "device",
    OBJ_MULTI_STATE_VALUE: "multi-state-value",
}

OBJECT_TYPE_BY_NAME = {v: k for k, v in OBJECT_TYPE_NAMES.items()}
OBJECT_TYPE_BY_NAME.update({
    "ai": OBJ_ANALOG_INPUT,
    "ao": OBJ_ANALOG_OUTPUT,
    "av": OBJ_ANALOG_VALUE,
    "bi": OBJ_BINARY_INPUT,
    "bo": OBJ_BINARY_OUTPUT,
    "bv": OBJ_BINARY_VALUE,
    "device": OBJ_DEVICE,
    "msv": OBJ_MULTI_STATE_VALUE,
})

# BACnet property identifiers
PROP_ACTIVE_TEXT = 4
PROP_ALL = 8
PROP_APDU_TIMEOUT = 11
PROP_DESCRIPTION = 28
PROP_EVENT_STATE = 36
PROP_INACTIVE_TEXT = 46
PROP_MAX_APDU_LENGTH_ACCEPTED = 62
PROP_MODEL_NAME = 70
PROP_NUMBER_OF_APDU_RETRIES = 73
PROP_OBJECT_IDENTIFIER = 75
PROP_OBJECT_LIST = 76
PROP_OBJECT_NAME = 77
PROP_OBJECT_TYPE = 79
PROP_OUT_OF_SERVICE = 81
PROP_PRESENT_VALUE = 85
PROP_PRIORITY_ARRAY = 87
PROP_PROTOCOL_REVISION = 139
PROP_PROTOCOL_VERSION = 98
PROP_RELIABILITY = 103
PROP_RELINQUISH_DEFAULT = 104
PROP_SEGMENTATION_SUPPORTED = 107
PROP_STATE_TEXT = 110
PROP_STATUS_FLAGS = 111
PROP_SYSTEM_STATUS = 112
PROP_UNITS = 117
PROP_VENDOR_IDENTIFIER = 120
PROP_VENDOR_NAME = 121

# BACnet services
SVC_SUBSCRIBE_COV = 5
SVC_READ_PROPERTY = 12
SVC_READ_PROPERTY_MULTIPLE = 14
SVC_WRITE_PROPERTY = 15
UNCONF_I_AM = 0
UNCONF_WHO_IS = 8

# BACnet error classes & codes
ERR_CLASS_OBJECT = 1
ERR_CLASS_PROPERTY = 2
ERR_CLASS_SERVICES = 5
ERR_INVALID_DATA_TYPE = 9
ERR_SERVICE_REQUEST_DENIED = 29
ERR_UNKNOWN_OBJECT = 31
ERR_UNKNOWN_PROPERTY = 32
ERR_VALUE_OUT_OF_RANGE = 37
ERR_WRITE_ACCESS_DENIED = 40
ERR_INVALID_ARRAY_INDEX = 42

WRITABLE_OBJECT_TYPES = frozenset({
    OBJ_ANALOG_OUTPUT,
    OBJ_ANALOG_VALUE,
    OBJ_BINARY_OUTPUT,
    OBJ_BINARY_VALUE,
    OBJ_MULTI_STATE_VALUE,
})
ANALOG_TYPES = frozenset({OBJ_ANALOG_INPUT, OBJ_ANALOG_OUTPUT, OBJ_ANALOG_VALUE})
BINARY_TYPES = frozenset({OBJ_BINARY_INPUT, OBJ_BINARY_OUTPUT, OBJ_BINARY_VALUE})


# --- Low-level BACnet tag & value codecs ------------------------------------

def _encode_tag_header(tag_num: int, is_ctx: bool, lvt: int) -> bytes:
    cls_bit = 0x08 if is_ctx else 0x00
    if tag_num < 15:
        if lvt < 5:
            return bytes([(tag_num << 4) | cls_bit | lvt])
        return bytes([(tag_num << 4) | cls_bit | 5]) + _encode_len(lvt)
    if lvt < 5:
        return bytes([0xF0 | cls_bit | lvt, tag_num])
    return bytes([0xF0 | cls_bit | 5, tag_num]) + _encode_len(lvt)


def _encode_len(length: int) -> bytes:
    if length < 254:
        return bytes([length])
    if length < 65536:
        return bytes([254, length >> 8, length & 0xFF])
    return bytes([255]) + length.to_bytes(4, "big")


def encode_ctx_open(tag_num: int) -> bytes:
    if tag_num < 15:
        return bytes([(tag_num << 4) | 0x08 | 6])
    return bytes([0xFE, tag_num])


def encode_ctx_close(tag_num: int) -> bytes:
    if tag_num < 15:
        return bytes([(tag_num << 4) | 0x08 | 7])
    return bytes([0xFF, tag_num])


def encode_ctx_bytes(tag_num: int, payload: bytes) -> bytes:
    return _encode_tag_header(tag_num, True, len(payload)) + payload


def encode_ctx_unsigned(tag_num: int, value: int) -> bytes:
    n = max(1, (value.bit_length() + 7) // 8)
    return encode_ctx_bytes(tag_num, value.to_bytes(n, "big"))


def encode_ctx_object_id(tag_num: int, obj_type: int, instance: int) -> bytes:
    raw = ((obj_type << 22) | (instance & 0x3FFFFF)).to_bytes(4, "big")
    return encode_ctx_bytes(tag_num, raw)


def encode_app_null() -> bytes:
    return b"\x00"


def encode_app_bool(value: bool) -> bytes:
    return b"\x11" if value else b"\x10"


def encode_app_unsigned(value: int) -> bytes:
    n = max(1, (value.bit_length() + 7) // 8)
    return _encode_tag_header(2, False, n) + value.to_bytes(n, "big")


def encode_app_real(value: float) -> bytes:
    return _encode_tag_header(4, False, 4) + struct.pack(">f", float(value))


def encode_app_enum(value: int) -> bytes:
    n = max(1, (value.bit_length() + 7) // 8)
    return _encode_tag_header(9, False, n) + value.to_bytes(n, "big")


def encode_app_string(text: str) -> bytes:
    payload = b"\x00" + text.encode("utf-8")
    return _encode_tag_header(7, False, len(payload)) + payload


def encode_app_bitstring(bits: tuple[bool, ...]) -> bytes:
    unused = (8 - (len(bits) % 8)) % 8
    byte_count = (len(bits) + 7) // 8
    buf = bytearray(byte_count)
    for idx, bit in enumerate(bits):
        if bit:
            buf[idx // 8] |= 1 << (7 - (idx % 8))
    payload = bytes([unused]) + bytes(buf)
    return _encode_tag_header(8, False, len(payload)) + payload


def encode_app_object_id(obj_type: int, instance: int) -> bytes:
    raw = ((obj_type << 22) | (instance & 0x3FFFFF)).to_bytes(4, "big")
    return _encode_tag_header(12, False, 4) + raw


def _read_tag(b: bytes, i: int):
    """Return (tag_num, is_ctx, lvt, val_start, val_len, next_i) or None."""
    if i >= len(b):
        return None
    t = b[i]
    num, ctx, lvt = t >> 4, bool(t & 0x08), t & 0x07
    i += 1
    if num == 15:
        if i >= len(b):
            return None
        num = b[i]
        i += 1
    if ctx and lvt in (6, 7):
        return num, True, lvt, i, 0, i
    if not ctx and num == 1:  # app BOOLEAN: value in lvt
        return num, False, lvt, i, 0, i
    if lvt == 5:
        if i >= len(b):
            return None
        ext = b[i]
        i += 1
        if ext == 254:
            if i + 2 > len(b):
                return None
            lvt = int.from_bytes(b[i : i + 2], "big")
            i += 2
        elif ext == 255:
            if i + 4 > len(b):
                return None
            lvt = int.from_bytes(b[i : i + 4], "big")
            i += 4
        else:
            lvt = ext
    if i + lvt > len(b):
        return None
    return num, ctx, lvt, i, lvt, i + lvt


def _decode_app_value(b: bytes, i: int):
    """Return (tag_num, python_value, next_i) or None."""
    t = _read_tag(b, i)
    if t is None or t[1]:
        return None
    num, _, lvt, start, ln, nxt = t
    v = b[start : start + ln]
    if num == 0:
        return num, None, nxt
    if num == 1:
        return num, bool(lvt), nxt
    if num == 2:
        return num, int.from_bytes(v, "big"), nxt
    if num == 3:
        return num, int.from_bytes(v, "big", signed=True), nxt
    if num == 4 and ln == 4:
        return num, round(struct.unpack(">f", v)[0], 6), nxt
    if num == 5 and ln == 8:
        return num, struct.unpack(">d", v)[0], nxt
    if num == 7 and ln >= 1:
        return num, v[1:].decode("utf-8", "replace"), nxt
    if num == 8 and ln >= 1:
        unused = v[0]
        bits = []
        for byte_idx in range(1, len(v)):
            for bit_idx in range(8):
                bits.append(bool(v[byte_idx] & (1 << (7 - bit_idx))))
        if unused:
            bits = bits[:-unused]
        return num, bits, nxt
    if num == 9:
        return num, int.from_bytes(v, "big"), nxt
    if num == 12 and ln == 4:
        oid = int.from_bytes(v, "big")
        return num, (oid >> 22, oid & 0x3FFFFF), nxt
    return num, v.hex(), nxt


# --- Dummy points & virtual BACnet device -----------------------------------

@dataclass
class BacnetPoint:
    obj_type: int
    instance: int
    name: str
    value: float | int | bool
    units: int = 95  # no-units
    writable: bool = False
    out_of_service: bool = False
    description: str = ""
    priority_array: list[float | int | None] = field(default_factory=lambda: [None] * 16)
    relinquish_default: float | int | bool | None = None
    active_text: str = ""
    inactive_text: str = ""
    state_text: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not 0 <= self.instance <= 0x3FFFFE:
            raise ValueError(f"BACnet instance out of range: {self.instance}")
        if self.writable and self.relinquish_default is None:
            self.relinquish_default = self.value

    def active_priority(self) -> int | None:
        for idx, slot in enumerate(self.priority_array, start=1):
            if slot is not None:
                return idx
        return None

    def resolve_value(self) -> float | int | bool:
        for slot in self.priority_array:
            if slot is not None:
                return slot
        return self.relinquish_default if self.relinquish_default is not None else self.value

    @property
    def key(self) -> tuple[int, int]:
        return (self.obj_type, self.instance)

    @property
    def type_name(self) -> str:
        return OBJECT_TYPE_NAMES.get(self.obj_type, f"object-{self.obj_type}")

    def to_dict(self) -> dict:
        d = {
            "obj_type": self.obj_type,
            "type_name": self.type_name,
            "instance": self.instance,
            "name": self.name,
            "value": self.value,
            "units": self.units,
            "writable": self.writable,
            "out_of_service": self.out_of_service,
            "description": self.description,
        }
        if self.writable:
            d["priority_array"] = list(self.priority_array)
            d["active_priority"] = self.active_priority()
            d["relinquish_default"] = self.relinquish_default
        return d


def default_points() -> list[BacnetPoint]:
    """Sensible HVAC dummy points for bench/trunk testing."""
    return [
        BacnetPoint(OBJ_ANALOG_INPUT, 1, "Zone_Temp", 72.5, units=64, writable=False, description="Simulated zone temperature (degF)"),
        BacnetPoint(OBJ_ANALOG_INPUT, 2, "Supply_Air_Temp", 55.0, units=64, writable=False, description="Simulated supply air temperature (degF)"),
        BacnetPoint(OBJ_ANALOG_OUTPUT, 1, "Damper_Cmd", 45.0, units=98, writable=True, description="Simulated damper command (%)"),
        BacnetPoint(OBJ_ANALOG_VALUE, 1, "Zone_Temp_Setpoint", 70.0, units=64, writable=True, description="Simulated zone cooling setpoint (degF)"),
        BacnetPoint(OBJ_BINARY_INPUT, 1, "Fan_Status", 1, writable=False, description="Simulated fan proof of flow", active_text="Running", inactive_text="Stopped"),
        BacnetPoint(OBJ_BINARY_OUTPUT, 1, "Fan_Cmd", 1, writable=True, description="Simulated fan start/stop command", active_text="On", inactive_text="Off"),
        BacnetPoint(OBJ_BINARY_VALUE, 1, "Occupied_Mode", 1, writable=True, description="Simulated occupancy schedule", active_text="Occupied", inactive_text="Unoccupied"),
        BacnetPoint(OBJ_MULTI_STATE_VALUE, 1, "System_Mode", 1, writable=True, description="1=Auto, 2=Heat, 3=Cool, 4=Off", state_text=["Auto", "Heat", "Cool", "Off"]),
    ]


def _encode_error(invoke_id: int, service: int, err_class: int, err_code: int) -> bytes:
    return (
        b"\x01\x00"
        + bytes([0x50, invoke_id, service])
        + encode_app_enum(err_class)
        + encode_app_enum(err_code)
    )


def _encode_simple_ack(invoke_id: int, service: int) -> bytes:
    return b"\x01\x00" + bytes([0x20, invoke_id, service])


def _encode_reject(invoke_id: int, reason: int) -> bytes:
    return b"\x01\x00" + bytes([0x60, invoke_id, reason])


@dataclass
class VirtualDevice:
    instance: int = 9120
    name: str = "BACnet-Laptop"
    vendor_id: int = 0
    vendor_name: str = "BACnetTools"
    model_name: str = "bacnet-tools Virtual Device"
    max_apdu: int = 480
    points: dict[tuple[int, int], BacnetPoint] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.points:
            for pt in default_points():
                self.points[pt.key] = pt

    def add_point(self, pt: BacnetPoint) -> None:
        self.points[pt.key] = pt

    def set_point(
        self,
        obj_type: int,
        instance: int,
        value: float | int | bool | None = None,
        *,
        out_of_service: bool | None = None,
    ) -> BacnetPoint:
        pt = self.points.get((obj_type, instance))
        if pt is None:
            raise KeyError(f"unknown point {obj_type},{instance}")
        if value is not None:
            if obj_type in ANALOG_TYPES:
                pt.value = float(value)
            elif obj_type in BINARY_TYPES:
                pt.value = 1 if int(bool(value)) or (isinstance(value, (int, float)) and value != 0) else 0
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    pt.value = 1 if value != 0 else 0
            else:
                pt.value = int(value)
        if out_of_service is not None:
            pt.out_of_service = bool(out_of_service)
        return pt

    def points_list(self) -> list[dict]:
        return [self.points[k].to_dict() for k in sorted(self.points)]

    def _object_list_ids(self) -> list[tuple[int, int]]:
        return [(OBJ_DEVICE, self.instance)] + sorted(self.points.keys())

    def _read_device_property(self, prop_id: int, array_index: int | None) -> tuple[bytes | None, tuple[int, int] | None]:
        if prop_id == PROP_OBJECT_IDENTIFIER:
            return encode_app_object_id(OBJ_DEVICE, self.instance), None
        if prop_id == PROP_OBJECT_NAME:
            return encode_app_string(self.name), None
        if prop_id == PROP_OBJECT_TYPE:
            return encode_app_enum(OBJ_DEVICE), None
        if prop_id == PROP_SYSTEM_STATUS:
            return encode_app_enum(0), None  # operational
        if prop_id == PROP_VENDOR_NAME:
            return encode_app_string(self.vendor_name), None
        if prop_id == PROP_VENDOR_IDENTIFIER:
            return encode_app_unsigned(self.vendor_id), None
        if prop_id == PROP_MODEL_NAME:
            return encode_app_string(self.model_name), None
        if prop_id == PROP_PROTOCOL_VERSION:
            return encode_app_unsigned(1), None
        if prop_id == PROP_PROTOCOL_REVISION:
            return encode_app_unsigned(14), None
        if prop_id == PROP_MAX_APDU_LENGTH_ACCEPTED:
            return encode_app_unsigned(self.max_apdu), None
        if prop_id == PROP_SEGMENTATION_SUPPORTED:
            return encode_app_enum(3), None  # no-segmentation
        if prop_id == PROP_APDU_TIMEOUT:
            return encode_app_unsigned(3000), None
        if prop_id == PROP_NUMBER_OF_APDU_RETRIES:
            return encode_app_unsigned(3), None
        if prop_id == PROP_OBJECT_LIST:
            ids = self._object_list_ids()
            if array_index is None:
                return b"".join(encode_app_object_id(t, i) for t, i in ids), None
            if array_index == 0:
                return encode_app_unsigned(len(ids)), None
            if 1 <= array_index <= len(ids):
                t, i = ids[array_index - 1]
                return encode_app_object_id(t, i), None
            return None, (ERR_CLASS_PROPERTY, ERR_INVALID_ARRAY_INDEX)
        return None, (ERR_CLASS_PROPERTY, ERR_UNKNOWN_PROPERTY)

    def _encode_point_val(self, pt: BacnetPoint, val) -> bytes:
        if pt.obj_type in ANALOG_TYPES:
            return encode_app_real(float(val))
        if pt.obj_type in BINARY_TYPES:
            return encode_app_enum(1 if val else 0)
        return encode_app_unsigned(int(val))

    def _read_point_property(
        self, pt: BacnetPoint, prop_id: int, array_index: int | None = None
    ) -> tuple[bytes | None, tuple[int, int] | None]:
        if prop_id == PROP_PRIORITY_ARRAY and pt.writable:
            if array_index is None:
                return b"".join(
                    encode_app_null() if v is None else self._encode_point_val(pt, v)
                    for v in pt.priority_array
                ), None
            if array_index == 0:
                return encode_app_unsigned(16), None
            if 1 <= array_index <= 16:
                v = pt.priority_array[array_index - 1]
                return (encode_app_null() if v is None else self._encode_point_val(pt, v)), None
            return None, (ERR_CLASS_PROPERTY, ERR_INVALID_ARRAY_INDEX)
        if prop_id == PROP_STATE_TEXT and pt.state_text:
            if array_index is None:
                return b"".join(encode_app_string(s) for s in pt.state_text), None
            if array_index == 0:
                return encode_app_unsigned(len(pt.state_text)), None
            if 1 <= array_index <= len(pt.state_text):
                return encode_app_string(pt.state_text[array_index - 1]), None
            return None, (ERR_CLASS_PROPERTY, ERR_INVALID_ARRAY_INDEX)
        if array_index is not None:
            return None, (ERR_CLASS_PROPERTY, ERR_INVALID_ARRAY_INDEX)
        if prop_id == PROP_ACTIVE_TEXT and pt.active_text:
            return encode_app_string(pt.active_text), None
        if prop_id == PROP_INACTIVE_TEXT and pt.inactive_text:
            return encode_app_string(pt.inactive_text), None
        if prop_id == PROP_OBJECT_IDENTIFIER:
            return encode_app_object_id(pt.obj_type, pt.instance), None
        if prop_id == PROP_OBJECT_NAME:
            return encode_app_string(pt.name), None
        if prop_id == PROP_OBJECT_TYPE:
            return encode_app_enum(pt.obj_type), None
        if prop_id == PROP_DESCRIPTION:
            return encode_app_string(pt.description), None
        if prop_id == PROP_STATUS_FLAGS:
            overridden = pt.active_priority() is not None
            return encode_app_bitstring((False, False, overridden, pt.out_of_service)), None
        if prop_id == PROP_EVENT_STATE:
            return encode_app_enum(0), None  # normal
        if prop_id == PROP_RELIABILITY:
            return encode_app_enum(0), None  # no-fault-detected
        if prop_id == PROP_OUT_OF_SERVICE:
            return encode_app_bool(pt.out_of_service), None
        if prop_id == PROP_UNITS and pt.obj_type in ANALOG_TYPES:
            return encode_app_enum(pt.units), None
        if prop_id == PROP_RELINQUISH_DEFAULT and pt.writable:
            rdef = pt.relinquish_default if pt.relinquish_default is not None else pt.value
            return self._encode_point_val(pt, rdef), None
        if prop_id == PROP_PRESENT_VALUE:
            return self._encode_point_val(pt, pt.value), None
        return None, (ERR_CLASS_PROPERTY, ERR_UNKNOWN_PROPERTY)

    def _read_property_value(
        self, obj_type: int, instance: int, prop_id: int, array_index: int | None = None
    ) -> tuple[bytes | None, tuple[int, int] | None]:
        if obj_type == OBJ_DEVICE and instance == self.instance:
            return self._read_device_property(prop_id, array_index)
        pt = self.points.get((obj_type, instance))
        if pt is None:
            return None, (ERR_CLASS_OBJECT, ERR_UNKNOWN_OBJECT)
        return self._read_point_property(pt, prop_id, array_index)

    def _handle_who_is(self, apdu: bacnet.Apdu) -> tuple[int, int, bytes] | None:
        b = apdu.body
        if len(b) >= 2:
            t0 = _read_tag(b, 0)
            if t0 is not None and t0[1] and t0[0] == 0:
                low = int.from_bytes(b[t0[3] : t0[3] + t0[4]], "big")
                t1 = _read_tag(b, t0[5])
                if t1 is not None and t1[1] and t1[0] == 1:
                    high = int.from_bytes(b[t1[3] : t1[3] + t1[4]], "big")
                    if not (low <= self.instance <= high):
                        return None
        return (DATA_NOT_EXPECTING_REPLY, BROADCAST, bacnet.encode_i_am(self.instance, self.vendor_id, self.max_apdu))

    def _handle_read_property(self, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes]:
        b = apdu.body
        invoke_id = apdu.invoke_id or 0
        t0 = _read_tag(b, 0)
        if t0 is None or not t0[1] or t0[0] != 0 or t0[4] != 4:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
        oid = int.from_bytes(b[t0[3] : t0[3] + 4], "big")
        obj_type, inst = oid >> 22, oid & 0x3FFFFF
        t1 = _read_tag(b, t0[5])
        if t1 is None or not t1[1] or t1[0] != 1:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
        prop_id = int.from_bytes(b[t1[3] : t1[3] + t1[4]], "big")
        array_index = None
        i = t1[5]
        if i < len(b):
            t2 = _read_tag(b, i)
            if t2 is not None and t2[1] and t2[0] == 2:
                array_index = int.from_bytes(b[t2[3] : t2[3] + t2[4]], "big")

        val_bytes, err = self._read_property_value(obj_type, inst, prop_id, array_index)
        if err is not None:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_READ_PROPERTY, err[0], err[1]))

        ack = (
            b"\x01\x00"
            + bytes([0x30, invoke_id, SVC_READ_PROPERTY])
            + encode_ctx_object_id(0, obj_type, inst)
            + encode_ctx_unsigned(1, prop_id)
            + (encode_ctx_unsigned(2, array_index) if array_index is not None else b"")
            + encode_ctx_open(3)
            + val_bytes
            + encode_ctx_close(3)
        )
        return (DATA_NOT_EXPECTING_REPLY, src_mac, ack)

    def _handle_read_property_multiple(self, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes]:
        b = apdu.body
        invoke_id = apdu.invoke_id or 0
        i = 0
        results = bytearray()
        while i < len(b):
            t_obj = _read_tag(b, i)
            if t_obj is None or not t_obj[1] or t_obj[0] != 0 or t_obj[4] != 4:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
            oid = int.from_bytes(b[t_obj[3] : t_obj[3] + 4], "big")
            obj_type, inst = oid >> 22, oid & 0x3FFFFF
            i = t_obj[5]
            t_open = _read_tag(b, i)
            if t_open is None or not t_open[1] or t_open[0] != 1 or t_open[2] != 6:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
            i = t_open[5]
            prop_refs: list[tuple[int, int | None]] = []
            while i < len(b):
                t_nxt = _read_tag(b, i)
                if t_nxt is None:
                    return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
                if t_nxt[1] and t_nxt[0] == 1 and t_nxt[2] == 7:
                    i = t_nxt[5]
                    break
                if not t_nxt[1] or t_nxt[0] != 0:
                    return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
                prop_id = int.from_bytes(b[t_nxt[3] : t_nxt[3] + t_nxt[4]], "big")
                i = t_nxt[5]
                arr_idx = None
                if i < len(b):
                    t_arr = _read_tag(b, i)
                    if t_arr is not None and t_arr[1] and t_arr[0] == 1 and t_arr[2] not in (6, 7):
                        arr_idx = int.from_bytes(b[t_arr[3] : t_arr[3] + t_arr[4]], "big")
                        i = t_arr[5]
                if prop_id == PROP_ALL:
                    if obj_type == OBJ_DEVICE and inst == self.instance:
                        for p in (PROP_OBJECT_IDENTIFIER, PROP_OBJECT_NAME, PROP_OBJECT_TYPE,
                                  PROP_VENDOR_NAME, PROP_VENDOR_IDENTIFIER, PROP_MODEL_NAME):
                            prop_refs.append((p, None))
                    else:
                        for p in (PROP_OBJECT_IDENTIFIER, PROP_OBJECT_NAME, PROP_OBJECT_TYPE,
                                  PROP_PRESENT_VALUE, PROP_STATUS_FLAGS, PROP_OUT_OF_SERVICE):
                            prop_refs.append((p, None))
                else:
                    prop_refs.append((prop_id, arr_idx))

            results += encode_ctx_object_id(0, obj_type, inst)
            results += encode_ctx_open(1)
            for prop_id, arr_idx in prop_refs:
                results += encode_ctx_unsigned(2, prop_id)
                if arr_idx is not None:
                    results += encode_ctx_unsigned(3, arr_idx)
                val_bytes, err = self._read_property_value(obj_type, inst, prop_id, arr_idx)
                if err is not None:
                    results += encode_ctx_open(5) + encode_app_enum(err[0]) + encode_app_enum(err[1]) + encode_ctx_close(5)
                else:
                    results += encode_ctx_open(4) + val_bytes + encode_ctx_close(4)
            results += encode_ctx_close(1)

        ack = b"\x01\x00" + bytes([0x30, invoke_id, SVC_READ_PROPERTY_MULTIPLE]) + bytes(results)
        return (DATA_NOT_EXPECTING_REPLY, src_mac, ack)

    def _handle_write_property(self, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes]:
        b = apdu.body
        invoke_id = apdu.invoke_id or 0
        t0 = _read_tag(b, 0)
        if t0 is None or not t0[1] or t0[0] != 0 or t0[4] != 4:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
        oid = int.from_bytes(b[t0[3] : t0[3] + 4], "big")
        obj_type, inst = oid >> 22, oid & 0x3FFFFF
        t1 = _read_tag(b, t0[5])
        if t1 is None or not t1[1] or t1[0] != 1:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
        prop_id = int.from_bytes(b[t1[3] : t1[3] + t1[4]], "big")
        i = t1[5]
        t_next = _read_tag(b, i)
        if t_next is not None and t_next[1] and t_next[0] == 2:
            i = t_next[5]
            t_next = _read_tag(b, i)
        if t_next is None or not t_next[1] or t_next[0] != 3 or t_next[2] != 6:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
        val = _decode_app_value(b, t_next[5])
        if val is None:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE))
        app_tag, py_val, after_val = val
        priority: int | None = None
        t_close = _read_tag(b, after_val)
        if t_close is not None and t_close[1] and t_close[0] == 3 and t_close[2] == 7:
            t_prio = _read_tag(b, t_close[5])
            if t_prio is not None and t_prio[1] and t_prio[0] == 4 and t_prio[2] not in (6, 7):
                p_val = int.from_bytes(b[t_prio[3] : t_prio[3] + t_prio[4]], "big")
                if not 1 <= p_val <= 16:
                    return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_VALUE_OUT_OF_RANGE))
                priority = p_val

        pt = self.points.get((obj_type, inst))
        if pt is None:
            if obj_type == OBJ_DEVICE and inst == self.instance:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_WRITE_ACCESS_DENIED))
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_OBJECT, ERR_UNKNOWN_OBJECT))

        if prop_id == PROP_OUT_OF_SERVICE:
            if app_tag != 1:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE))
            pt.out_of_service = bool(py_val)
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_simple_ack(invoke_id, SVC_WRITE_PROPERTY))

        if prop_id != PROP_PRESENT_VALUE:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_WRITE_ACCESS_DENIED))

        if not pt.writable and not pt.out_of_service:
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_WRITE_ACCESS_DENIED))

        if app_tag == 0:  # NULL -> relinquish priority slot
            prio = priority or 16
            pt.priority_array[prio - 1] = None
            pt.value = pt.resolve_value()
            return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_simple_ack(invoke_id, SVC_WRITE_PROPERTY))

        if pt.obj_type in ANALOG_TYPES:
            if app_tag in (2, 3, 4, 5):
                typed_val: float | int = float(py_val)
            else:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE))
        elif pt.obj_type in BINARY_TYPES:
            if app_tag in (1, 2, 9):
                typed_val = 1 if py_val else 0
            else:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE))
        else:  # MSV
            if app_tag in (2, 9) and int(py_val) >= 1:
                typed_val = int(py_val)
            else:
                return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_error(invoke_id, SVC_WRITE_PROPERTY, ERR_CLASS_PROPERTY, ERR_VALUE_OUT_OF_RANGE))

        if priority is not None:
            pt.priority_array[priority - 1] = typed_val
            pt.value = pt.resolve_value()
        else:
            pt.priority_array[15] = typed_val
            pt.value = pt.resolve_value()

        return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_simple_ack(invoke_id, SVC_WRITE_PROPERTY))

    def handle_npdu_apdu(self, npdu: bacnet.Npdu, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes] | None:
        if npdu.network_message is not None:
            return None
        if apdu.pdu_type == bacnet.PDU_UNCONFIRMED:
            if apdu.service == UNCONF_WHO_IS:
                return self._handle_who_is(apdu)
            return None
        if apdu.pdu_type == bacnet.PDU_CONFIRMED:
            if apdu.service == SVC_READ_PROPERTY:
                return self._handle_read_property(apdu, src_mac)
            if apdu.service == SVC_READ_PROPERTY_MULTIPLE:
                return self._handle_read_property_multiple(apdu, src_mac)
            if apdu.service == SVC_WRITE_PROPERTY:
                return self._handle_write_property(apdu, src_mac)
            return (
                DATA_NOT_EXPECTING_REPLY,
                src_mac,
                _encode_error(apdu.invoke_id or 0, apdu.service or 0, ERR_CLASS_SERVICES, ERR_SERVICE_REQUEST_DENIED),
            )
        return None

    def handle_npdu(self, npdu_bytes: bytes, src_addr: int = 0) -> tuple[bool, bytes] | None:
        """Transport-agnostic NPDU handler: returns (is_broadcast, reply_npdu_bytes) or None."""
        npdu = bacnet.parse_npdu(npdu_bytes)
        if npdu is None or npdu.network_message is not None:
            return None
        apdu = bacnet.parse_apdu(npdu.payload)
        if apdu is None:
            return None
        res = self.handle_npdu_apdu(npdu, apdu, src_addr)
        if res is None:
            return None
        _, dst, reply_npdu = res
        return (dst == BROADCAST, reply_npdu)


# --- Client-side request builders & response decoders -----------------------

def build_who_is(low: int | None = None, high: int | None = None) -> bytes:
    payload = bacnet.encode_who_is()
    if low is not None and high is not None:
        payload += encode_ctx_unsigned(0, low) + encode_ctx_unsigned(1, high)
    return payload


def build_read_property(
    invoke_id: int,
    obj_type: int,
    instance: int,
    prop_id: int = PROP_PRESENT_VALUE,
    array_index: int | None = None,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    body = encode_ctx_object_id(0, obj_type, instance) + encode_ctx_unsigned(1, prop_id)
    if array_index is not None:
        body += encode_ctx_unsigned(2, array_index)
    npdu = b"\x01\x04" + bytes([0x02, 0x75, invoke_id & 0xFF, SVC_READ_PROPERTY]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_write_property(
    invoke_id: int,
    obj_type: int,
    instance: int,
    prop_id: int,
    value: float | int | bool | str,
    value_type: str | None = None,
    priority: int | None = None,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    vtype = (value_type or "").lower()
    if vtype == "null":
        val_bytes = encode_app_null()
    elif vtype == "bool" or isinstance(value, bool):
        val_bytes = encode_app_bool(bool(value))
    elif vtype == "enum" or (not vtype and obj_type in BINARY_TYPES and prop_id == PROP_PRESENT_VALUE):
        val_bytes = encode_app_enum(int(value))
    elif vtype == "unsigned" or (not vtype and obj_type == OBJ_MULTI_STATE_VALUE and prop_id == PROP_PRESENT_VALUE):
        val_bytes = encode_app_unsigned(int(value))
    elif vtype == "string" or isinstance(value, str):
        val_bytes = encode_app_string(str(value))
    else:
        val_bytes = encode_app_real(float(value))

    body = (
        encode_ctx_object_id(0, obj_type, instance)
        + encode_ctx_unsigned(1, prop_id)
        + encode_ctx_open(3)
        + val_bytes
        + encode_ctx_close(3)
    )
    if priority is not None:
        body += encode_ctx_unsigned(4, priority)
    npdu = b"\x01\x04" + bytes([0x00, 0x05, invoke_id & 0xFF, SVC_WRITE_PROPERTY]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def decode_client_response(apdu: bacnet.Apdu, src: int | str) -> dict | None:
    """Decode a confirmed-service response (SimpleAck/ComplexAck/Error/Reject/Abort)."""
    if apdu.pdu_type not in bacnet.RESPONSE_PDUS:
        return None
    out: dict = {
        "src": src,
        "invoke_id": apdu.invoke_id,
        "service": apdu.service_name,
        "ok": apdu.pdu_type in (bacnet.PDU_SIMPLE_ACK, bacnet.PDU_COMPLEX_ACK),
    }
    if apdu.pdu_type == bacnet.PDU_SIMPLE_ACK:
        out["pdu"] = "SimpleAck"
        out["value"] = "ok"
        return out
    if apdu.pdu_type == bacnet.PDU_ERROR:
        out["pdu"] = "Error"
        v0 = _decode_app_value(apdu.body, 0)
        v1 = _decode_app_value(apdu.body, v0[2]) if v0 else None
        out["error"] = f"class={v0[1] if v0 else '?'} code={v1[1] if v1 else '?'}"
        return out
    if apdu.pdu_type == bacnet.PDU_REJECT:
        out["pdu"] = "Reject"
        out["error"] = f"reason={apdu.body[0] if apdu.body else '?'}"
        return out
    if apdu.pdu_type == bacnet.PDU_ABORT:
        out["pdu"] = "Abort"
        out["error"] = f"reason={apdu.body[0] if apdu.body else '?'}"
        return out

    # ComplexAck
    out["pdu"] = "ComplexAck"
    if apdu.service == SVC_READ_PROPERTY:
        b = apdu.body
        t0 = _read_tag(b, 0)
        t1 = _read_tag(b, t0[5]) if t0 else None
        if t0 and t1:
            oid = int.from_bytes(b[t0[3] : t0[3] + 4], "big")
            out["object"] = f"{OBJECT_TYPE_NAMES.get(oid >> 22, f'type-{oid >> 22}')},{oid & 0x3FFFFF}"
            out["property"] = int.from_bytes(b[t1[3] : t1[3] + t1[4]], "big")
            i = t1[5]
            t_maybe = _read_tag(b, i)
            if t_maybe and t_maybe[1] and t_maybe[0] == 2:
                i = t_maybe[5]
                t_maybe = _read_tag(b, i)
            if t_maybe and t_maybe[1] and t_maybe[0] == 3 and t_maybe[2] == 6:
                vals = []
                vi = t_maybe[5]
                while vi < len(b):
                    tc = _read_tag(b, vi)
                    if tc is None or (tc[1] and tc[0] == 3 and tc[2] == 7):
                        break
                    dv = _decode_app_value(b, vi)
                    if dv is None:
                        break
                    vals.append(dv[1])
                    vi = dv[2]
                out["value"] = vals[0] if len(vals) == 1 else vals
    return out


def build_read_property_multiple(
    invoke_id: int,
    specs: list[tuple[int, int, list[int]]],
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a ReadPropertyMultiple NPDU for [(obj_type, instance, [prop_id, ...]), ...]."""
    body = bytearray()
    for obj_type, instance, props in specs:
        body += encode_ctx_object_id(0, obj_type, instance)
        body += encode_ctx_open(1)
        for pid in props:
            body += encode_ctx_unsigned(0, pid)
        body += encode_ctx_close(1)
    npdu = b"\x01\x04" + bytes([0x02, 0x75, invoke_id & 0xFF, SVC_READ_PROPERTY_MULTIPLE]) + bytes(body)
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def decode_rpm_ack(apdu: bacnet.Apdu) -> list[dict]:
    """Decode a ReadPropertyMultiple ComplexAck into [{object, properties: [{property, value|error}]}]."""
    b = apdu.body
    i = 0
    out: list[dict] = []
    while i < len(b):
        t_obj = _read_tag(b, i)
        if t_obj is None or not t_obj[1] or t_obj[0] != 0 or t_obj[4] != 4:
            break
        oid = int.from_bytes(b[t_obj[3] : t_obj[3] + 4], "big")
        obj_label = f"{OBJECT_TYPE_NAMES.get(oid >> 22, f'type-{oid >> 22}')},{oid & 0x3FFFFF}"
        i = t_obj[5]
        t_open = _read_tag(b, i)
        if t_open is None or not t_open[1] or t_open[0] != 1 or t_open[2] != 6:
            break
        i = t_open[5]
        props: list[dict] = []
        while i < len(b):
            tc = _read_tag(b, i)
            if tc is None:
                break
            if tc[1] and tc[0] == 1 and tc[2] == 7:
                i = tc[5]
                break
            if not tc[1] or tc[0] != 2:
                break
            prop_id = int.from_bytes(b[tc[3] : tc[3] + tc[4]], "big")
            i = tc[5]
            t_arr = _read_tag(b, i)
            if t_arr and t_arr[1] and t_arr[0] == 3 and t_arr[2] not in (6, 7):
                i = t_arr[5]
            t_res = _read_tag(b, i)
            if t_res is None or not t_res[1] or t_res[2] != 6:
                break
            i = t_res[5]
            res_tag = t_res[0]
            vals = []
            while i < len(b):
                t_end = _read_tag(b, i)
                if t_end is None or (t_end[1] and t_end[0] == res_tag and t_end[2] == 7):
                    if t_end:
                        i = t_end[5]
                    break
                dv = _decode_app_value(b, i)
                if dv is None:
                    break
                vals.append(dv[1])
                i = dv[2]
            if res_tag == 5 and len(vals) >= 2:
                props.append({"property": prop_id, "error": f"class={vals[0]} code={vals[1]}"})
            else:
                props.append({"property": prop_id, "value": vals[0] if len(vals) == 1 else vals})
        out.append({"object": obj_label, "properties": props})
    return out


def build_who_has(
    *,
    obj_type: int | None = None,
    instance: int | None = None,
    obj_name: str | None = None,
) -> bytes:
    """Build a global-broadcast Who-Has NPDU (by object ID or object name)."""
    body = bytearray()
    if obj_name is not None:
        raw = b"\x00" + obj_name.encode("utf-8")
        body += encode_ctx_bytes(3, raw)
    elif obj_type is not None and instance is not None:
        body += encode_ctx_object_id(2, obj_type, instance)
    else:
        raise ValueError("Who-Has requires either obj_name or (obj_type, instance)")
    return bacnet.GLOBAL_BROADCAST_NPDU + b"\x10\x07" + bytes(body)


def parse_i_have(body: bytes) -> dict | None:
    """Decode an I-Have body -> {device_instance, object_type, object_instance, object_name}."""
    d0 = _decode_app_value(body, 0)
    d1 = _decode_app_value(body, d0[2]) if d0 else None
    d2 = _decode_app_value(body, d1[2]) if d1 else None
    if not d0 or not d1 or not d2:
        return None
    if not isinstance(d0[1], tuple) or not isinstance(d1[1], tuple):
        return None
    return {
        "device_instance": d0[1][1],
        "object_type": d1[1][0],
        "object_instance": d1[1][1],
        "object_name": str(d2[1]),
    }


def build_time_sync(
    year: int,
    month: int,
    day: int,
    dow: int,
    hour: int,
    minute: int,
    second: int,
    hundredths: int = 0,
    *,
    utc: bool = False,
) -> bytes:
    """Build a TimeSynchronization (service 6) or UTCTimeSynchronization (service 9) NPDU."""
    svc = 9 if utc else 6
    date_tag = bytes([0xA4, (year - 1900) & 0xFF, month & 0xFF, day & 0xFF, dow & 0xFF])
    time_tag = bytes([0xB4, hour & 0xFF, minute & 0xFF, second & 0xFF, hundredths & 0xFF])
    return bacnet.GLOBAL_BROADCAST_NPDU + bytes([0x10, svc]) + date_tag + time_tag


def build_subscribe_cov(
    invoke_id: int,
    process_id: int,
    obj_type: int,
    instance: int,
    *,
    confirmed: bool = False,
    lifetime_s: int = 300,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a SubscribeCOV (confirmed service 5) NPDU."""
    body = (
        encode_ctx_unsigned(0, process_id)
        + encode_ctx_object_id(1, obj_type, instance)
        + encode_ctx_bytes(2, bytes([1 if confirmed else 0]))
        + encode_ctx_unsigned(3, lifetime_s)
    )
    npdu = b"\x01\x04" + bytes([0x00, 0x05, invoke_id & 0xFF, SVC_SUBSCRIBE_COV]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)
