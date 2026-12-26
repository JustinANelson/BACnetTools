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
PROP_APPLICATION_SOFTWARE_VERSION = 12
PROP_DESCRIPTION = 28
PROP_EVENT_STATE = 36
PROP_FIRMWARE_REVISION = 44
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
PROP_TIME_OF_DEVICE_RESTART = 203
PROP_UNITS = 117
PROP_VENDOR_IDENTIFIER = 120
PROP_VENDOR_NAME = 121

# BACnet services
SVC_ACKNOWLEDGE_ALARM = 0
SVC_GET_ALARM_SUMMARY = 3
SVC_SUBSCRIBE_COV = 5
SVC_READ_PROPERTY = 12
SVC_READ_PROPERTY_MULTIPLE = 14
SVC_WRITE_PROPERTY = 15
SVC_WRITE_PROPERTY_MULTIPLE = 16
SVC_DEVICE_COMM_CONTROL = 17
SVC_REINITIALIZE_DEVICE = 20
SVC_READ_RANGE = 26
SVC_GET_EVENT_INFORMATION = 29
UNCONF_I_AM = 0
UNCONF_COV_NOTIFICATION = 2
UNCONF_WHO_IS = 8
SVC_CONFIRMED_COV_NOTIFICATION = 1

# BACnet error classes & codes
ERR_CLASS_OBJECT = 1
ERR_CLASS_PROPERTY = 2
ERR_CLASS_SERVICES = 5
ERR_INVALID_DATA_TYPE = 9
ABORT_SEGMENTATION_NOT_SUPPORTED = 4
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
        return num, bacnet.decode_char_string(v), nxt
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


def _encode_wpm_error(
    invoke_id: int, err_class: int, err_code: int, obj_type: int, instance: int, prop_id: int
) -> bytes:
    """WritePropertyMultiple-Error: the error plus the first write that failed."""
    return (
        b"\x01\x00"
        + bytes([0x50, invoke_id, SVC_WRITE_PROPERTY_MULTIPLE])
        + encode_ctx_open(0)
        + encode_app_enum(err_class)
        + encode_app_enum(err_code)
        + encode_ctx_close(0)
        + encode_ctx_open(1)
        + encode_ctx_object_id(0, obj_type, instance)
        + encode_ctx_unsigned(1, prop_id)
        + encode_ctx_close(1)
    )


def _encode_simple_ack(invoke_id: int, service: int) -> bytes:
    return b"\x01\x00" + bytes([0x20, invoke_id, service])


def _encode_reject(invoke_id: int, reason: int) -> bytes:
    return b"\x01\x00" + bytes([0x60, invoke_id, reason])


def _encode_abort(invoke_id: int, reason: int) -> bytes:
    return b"\x01\x00" + bytes([0x71, invoke_id, reason])


@dataclass
class VirtualDevice:
    instance: int = 9120
    name: str = "BACnet-Laptop"
    vendor_id: int = 0
    vendor_name: str = "BACnetTools"
    model_name: str = "bacnet-tools Virtual Device"
    max_apdu: int = 480
    firmware: str = "1.0"
    application: str = "1.0"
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
        if prop_id == PROP_FIRMWARE_REVISION:
            return encode_app_string(self.firmware), None
        if prop_id == PROP_APPLICATION_SOFTWARE_VERSION:
            return encode_app_string(self.application), None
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

    def _apply_point_write(
        self,
        obj_type: int,
        inst: int,
        prop_id: int,
        app_tag: int,
        py_val,
        priority: int | None,
    ) -> tuple[int, int] | None:
        pt = self.points.get((obj_type, inst))
        if pt is None:
            if obj_type == OBJ_DEVICE and inst == self.instance:
                return (ERR_CLASS_PROPERTY, ERR_WRITE_ACCESS_DENIED)
            return (ERR_CLASS_OBJECT, ERR_UNKNOWN_OBJECT)
        if prop_id == PROP_OUT_OF_SERVICE:
            if app_tag != 1:
                return (ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE)
            pt.out_of_service = bool(py_val)
            return None
        if prop_id != PROP_PRESENT_VALUE:
            return (ERR_CLASS_PROPERTY, ERR_WRITE_ACCESS_DENIED)
        if not pt.writable and not pt.out_of_service:
            return (ERR_CLASS_PROPERTY, ERR_WRITE_ACCESS_DENIED)
        if app_tag == 0:  # NULL -> relinquish priority slot
            prio = priority or 16
            pt.priority_array[prio - 1] = None
            pt.value = pt.resolve_value()
            return None
        if pt.obj_type in ANALOG_TYPES:
            if app_tag in (2, 3, 4, 5):
                typed_val: float | int = float(py_val)
            else:
                return (ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE)
        elif pt.obj_type in BINARY_TYPES:
            if app_tag in (1, 2, 9):
                typed_val = 1 if py_val else 0
            else:
                return (ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE)
        else:  # MSV
            if app_tag in (2, 9) and int(py_val) >= 1:
                typed_val = int(py_val)
            else:
                return (ERR_CLASS_PROPERTY, ERR_VALUE_OUT_OF_RANGE)
        if priority is not None:
            pt.priority_array[priority - 1] = typed_val
        else:
            pt.priority_array[15] = typed_val
        pt.value = pt.resolve_value()
        return None

    def _handle_write_property_multiple(self, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes]:
        b = apdu.body
        invoke_id = apdu.invoke_id or 0
        i = 0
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
                t_maybe = _read_tag(b, i)
                if t_maybe is not None and t_maybe[1] and t_maybe[0] == 1 and t_maybe[2] not in (6, 7):
                    i = t_maybe[5]
                    t_maybe = _read_tag(b, i)
                if t_maybe is None or not t_maybe[1] or t_maybe[0] != 2 or t_maybe[2] != 6:
                    return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
                val = _decode_app_value(b, t_maybe[5])
                if val is None:
                    return (
                        DATA_NOT_EXPECTING_REPLY,
                        src_mac,
                        _encode_wpm_error(invoke_id, ERR_CLASS_PROPERTY, ERR_INVALID_DATA_TYPE, obj_type, inst, prop_id),
                    )
                app_tag, py_val, after_val = val
                t_close = _read_tag(b, after_val)
                if t_close is None or not t_close[1] or t_close[0] != 2 or t_close[2] != 7:
                    return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_reject(invoke_id, 4))
                i = t_close[5]
                priority: int | None = None
                t_prio = _read_tag(b, i)
                if t_prio is not None and t_prio[1] and t_prio[0] == 3 and t_prio[2] not in (6, 7):
                    p_val = int.from_bytes(b[t_prio[3] : t_prio[3] + t_prio[4]], "big")
                    if not 1 <= p_val <= 16:
                        return (
                            DATA_NOT_EXPECTING_REPLY,
                            src_mac,
                            _encode_wpm_error(invoke_id, ERR_CLASS_PROPERTY, ERR_VALUE_OUT_OF_RANGE, obj_type, inst, prop_id),
                        )
                    priority = p_val
                    i = t_prio[5]
                err = self._apply_point_write(obj_type, inst, prop_id, app_tag, py_val, priority)
                if err is not None:
                    return (
                        DATA_NOT_EXPECTING_REPLY,
                        src_mac,
                        _encode_wpm_error(invoke_id, err[0], err[1], obj_type, inst, prop_id),
                    )
        return (DATA_NOT_EXPECTING_REPLY, src_mac, _encode_simple_ack(invoke_id, SVC_WRITE_PROPERTY_MULTIPLE))

    def handle_npdu_apdu(self, npdu: bacnet.Npdu, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes] | None:
        """Answer one request as `(frame_type, destination_mac, reply_npdu)`, or None if there is no reply."""
        if npdu.network_message is not None or npdu.dnet not in (None, 0xFFFF):
            return None  # network-layer traffic, or addressed to a station on another network
        res = self._handle_apdu(apdu, src_mac)
        if res is None or res[1] == BROADCAST:
            return res
        frame_type, dst, reply = res
        answer = bacnet.parse_npdu(reply)
        if apdu.max_apdu is not None and answer is not None and len(answer.payload) > apdu.max_apdu:
            reply = _encode_abort(apdu.invoke_id or 0, ABORT_SEGMENTATION_NOT_SUPPORTED)
        # A request from behind a router carries its origin in SNET/SADR; the reply must go back there.
        return frame_type, dst, bacnet.reroute_npdu(reply, dnet=npdu.snet, dadr=npdu.sadr or b"")

    def _handle_apdu(self, apdu: bacnet.Apdu, src_mac: int) -> tuple[int, int, bytes] | None:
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
            if apdu.service == SVC_WRITE_PROPERTY_MULTIPLE:
                return self._handle_write_property_multiple(apdu, src_mac)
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


def _read_header(segmented: bool) -> bytes:
    """First two octets of a read request: accepts 1476-octet APDUs, in segments or not."""
    return b"\x02\x75" if segmented else b"\x00\x05"


def build_read_property(
    invoke_id: int,
    obj_type: int,
    instance: int,
    prop_id: int = PROP_PRESENT_VALUE,
    array_index: int | None = None,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
    segmented: bool = True,
) -> bytes:
    """Build a ReadProperty NPDU; `segmented` says whether the caller can reassemble a segmented reply."""
    body = encode_ctx_object_id(0, obj_type, instance) + encode_ctx_unsigned(1, prop_id)
    if array_index is not None:
        body += encode_ctx_unsigned(2, array_index)
    npdu = b"\x01\x04" + _read_header(segmented) + bytes([invoke_id & 0xFF, SVC_READ_PROPERTY]) + body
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


def _decode_wpm_error(b: bytes, i: int, out: dict) -> dict:
    """Fill `out` from a WritePropertyMultiple-Error body, starting after opening tag 0.

    `first_failed` is (obj_type, instance, prop_id): writes ahead of it were applied.
    """
    v0 = _decode_app_value(b, i)
    v1 = _decode_app_value(b, v0[2]) if v0 else None
    out["error"] = f"class={v0[1] if v0 else '?'} code={v1[1] if v1 else '?'}"
    t_close = _read_tag(b, v1[2]) if v1 else None
    t_open = _read_tag(b, t_close[5]) if t_close else None
    t_obj = _read_tag(b, t_open[5]) if t_open else None
    t_prop = _read_tag(b, t_obj[5]) if t_obj else None
    if t_prop and t_obj[1] and t_obj[0] == 0 and t_obj[4] == 4 and t_prop[1] and t_prop[0] == 1:
        oid = int.from_bytes(b[t_obj[3] : t_obj[3] + 4], "big")
        prop = int.from_bytes(b[t_prop[3] : t_prop[3] + t_prop[4]], "big")
        out["first_failed"] = (oid >> 22, oid & 0x3FFFFF, prop)
    return out


def read_in_batches(items: list, read_batch, size: int) -> dict:
    """Read `items` up to `size` at a time, adapting to what the device accepts.

    `read_batch(chunk)` returns `(response, {item: result})`. A refused batch is split,
    and the size grows again unless the reply was too big. Stops early if the device
    does not support batches or stops answering. Items absent from the result still
    have to be read one at a time.
    """
    results: dict = {}
    pos = timeouts = 0
    limit = size = max(1, size)
    while pos < len(items):
        chunk = items[pos : pos + size]
        resp, got = read_batch(chunk)
        if resp.get("ok") and got:
            results.update(got)
            pos += len(chunk)
            timeouts = 0
            size = min(limit, size * 2)
            continue
        timed_out = resp.get("error") == "timeout"
        timeouts = timeouts + 1 if timed_out else 0
        if timeouts >= 2 or _rejected_service(resp):
            break
        if len(chunk) == 1:
            if not results:
                break
            pos += 1
            continue
        size = len(chunk) // 2
        if timed_out or resp.get("pdu") == "Abort":
            limit = size
    return results


def _rejected_service(resp: dict) -> bool:
    return resp.get("pdu") == "Reject" and resp.get("error") == "reason=9"  # unrecognized-service


def _object_ids(value: object) -> list[tuple[int, int]]:
    """Object identifiers in a decoded object-list value, which may hold just one."""
    entries = [value] if isinstance(value, tuple) else value if isinstance(value, list) else []
    return [(int(v[0]), int(v[1])) for v in entries if isinstance(v, tuple) and len(v) == 2]


def collect_object_list(
    read_index, *, expected: int | None = None, read_batch=None, batch_size: int = 1, read_all=None,
    max_consecutive_failures: int = 3,
) -> tuple[list[tuple[int, int]], int | None, list[int]]:
    """Read a Device object-list, in batches where possible, else one array element at a time.

    `read_index(i)` returns a decoded ReadProperty response, `read_batch` is as for
    `read_in_batches`, and `read_all()` reads the whole array at once. Returns
    `(object_ids, expected_count, missing_indexes)`; `expected_count` is None if
    the array size could not be read. Failed elements get a second pass, unless the
    device stopped answering altogether.
    """
    if expected is None:
        size = read_index(0)
        if not size.get("ok") or not isinstance(size.get("value"), int):
            return [], None, []
        expected = int(size["value"])
    pending = list(range(1, expected + 1))
    found: dict[int, tuple[int, int]] = read_in_batches(pending, read_batch, batch_size) if read_batch else {}
    if not found and read_all is not None and expected > 1:
        ids = _object_ids(read_all().get("value"))
        if len(ids) == expected:
            found = dict(enumerate(ids, start=1))
    pending = [i for i in pending if i not in found]
    for _pass in range(2):
        failures = 0
        for idx in pending:
            res = read_index(idx)
            val = res.get("value")
            if res.get("ok") and isinstance(val, tuple) and len(val) == 2:
                found[idx] = (int(val[0]), int(val[1]))
                failures = 0
                continue
            failures += 1
            if failures >= max_consecutive_failures:
                break
        pending = [i for i in pending if i not in found]
        if not pending or failures >= max_consecutive_failures:
            break
    return [found[i] for i in sorted(found)], expected, pending


def walk_objects(read, read_many, instance: int) -> dict:
    """Read a device's identity and every object's name, value and units.

    `read(obj_type, instance, prop, index=None)` and `read_many(specs)` send one
    ReadProperty or ReadPropertyMultiple and return the decoded response, with
    `error` set to "timeout" when nothing answered. Devices without
    ReadPropertyMultiple are read one property at a time.
    """
    identity = (PROP_OBJECT_NAME, PROP_VENDOR_NAME, PROP_MODEL_NAME, PROP_MAX_APDU_LENGTH_ACCEPTED)
    resp = read_many([(OBJ_DEVICE, instance, [*identity, (PROP_OBJECT_LIST, 0)])])
    batched = not _rejected_service(resp)
    props = _rpm_values(resp).get((OBJ_DEVICE, instance))
    if props is None:
        props = {(p, None): read(OBJ_DEVICE, instance, p).get("value") for p in identity[:3]}
    max_apdu = props.get((PROP_MAX_APDU_LENGTH_ACCEPTED, None))
    if not isinstance(max_apdu, int):
        max_apdu = 480

    def read_indexes(chunk: list[int]) -> tuple[dict, dict]:
        r = read_many([(OBJ_DEVICE, instance, [(PROP_OBJECT_LIST, i) for i in chunk])])
        vals = _rpm_values(r).get((OBJ_DEVICE, instance), {})
        return r, {i: v for (p, i), v in vals.items() if p == PROP_OBJECT_LIST and isinstance(v, tuple) and len(v) == 2}

    def read_all() -> dict:
        return read(OBJ_DEVICE, instance, PROP_OBJECT_LIST)

    size = props.get((PROP_OBJECT_LIST, 0))
    # Batch sizes come from typical reply sizes: about 15 octets a list entry and 55 an object.
    obj_ids, expected, missing = collect_object_list(
        lambda i: read(OBJ_DEVICE, instance, PROP_OBJECT_LIST, i),
        expected=size if isinstance(size, int) else None,
        read_batch=read_indexes if batched else None,
        batch_size=min(60, max_apdu // 15),
        read_all=read_all,
    )
    if expected is None:  # no array access: ask for the whole list at once
        whole = read_all()
        if whole.get("ok"):
            obj_ids = _object_ids(whole.get("value"))
            expected = len(obj_ids)

    targets = [oid for oid in obj_ids if oid != (OBJ_DEVICE, instance)]

    def read_values(chunk: list[tuple[int, int]]) -> tuple[dict, dict]:
        r = read_many([(ot, inst, [PROP_OBJECT_NAME, PROP_PRESENT_VALUE, PROP_UNITS]) for ot, inst in chunk])
        return r, {oid: vals for oid, vals in _rpm_values(r).items() if oid in chunk}

    values = read_in_batches(targets, read_values, min(25, max_apdu // 55)) if batched else {}
    unread = silent = 0
    objects = []
    for ot, inst in targets:
        vals = values.get((ot, inst))
        if vals is None and silent < 3:
            name, value = read(ot, inst, PROP_OBJECT_NAME), read(ot, inst, PROP_PRESENT_VALUE)
            vals = {(PROP_OBJECT_NAME, None): name.get("value") if name.get("ok") else None,
                    (PROP_PRESENT_VALUE, None): value.get("value") if value.get("ok") else None}
            if "timeout" in (name.get("error"), value.get("error")):
                unread += 1
            silent = silent + 1 if name.get("error") == value.get("error") == "timeout" else 0
        elif vals is None:  # the device stopped answering; don't wait for every remaining object
            vals = {}
            unread += 1
        uid = vals.get((PROP_UNITS, None))
        objects.append({
            "obj_type": ot,
            "type_name": OBJECT_TYPE_NAMES.get(ot, f"object-{ot}"),
            "instance": inst,
            "name": vals.get((PROP_OBJECT_NAME, None)),
            "present_value": vals.get((PROP_PRESENT_VALUE, None)),
            "units": uid,
            "unit_name": bacnet.ENGINEERING_UNITS.get(uid) if isinstance(uid, int) else None,
        })
    return {
        "instance": instance,
        "name": props.get((PROP_OBJECT_NAME, None)),
        "vendor_name": props.get((PROP_VENDOR_NAME, None)),
        "model_name": props.get((PROP_MODEL_NAME, None)),
        "objects": objects,
        **walk_completeness(expected, missing, unread),
    }


def _rpm_values(resp: dict) -> dict[tuple[int, int], dict[tuple[int, int | None], object]]:
    """Index a decoded ReadPropertyMultiple reply: {object: {(property, array_index): value}}, errors left out."""
    if not resp.get("ok"):
        return {}
    return {
        (e["obj_type"], e["instance"]): {
            (p["property"], p.get("array_index")): p["value"] for p in e["properties"] if "value" in p
        }
        for e in resp.get("objects") or []
    }


def walk_completeness(expected: int | None, missing: list[int], unread: int) -> dict:
    """Describe how much of a device walk succeeded, for merging into the walk result."""
    warnings = []
    if expected is None:
        warnings.append("object-list could not be read")
    if missing:
        warnings.append(f"{len(missing)} of {expected} object-list entries could not be read")
    if unread:
        warnings.append(f"{unread} object(s) did not answer when their values were read")
    return {
        "complete": not warnings,
        "expected_objects": expected,
        "missing_indexes": missing,
        "warnings": warnings,
    }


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
    if apdu.segmented:  # one segment is not an answer; callers must reassemble first
        out.update(ok=False, pdu="ComplexAck", error="segmented response was not reassembled")
        return out
    if apdu.pdu_type == bacnet.PDU_SIMPLE_ACK:
        out["pdu"] = "SimpleAck"
        out["value"] = "ok"
        return out
    if apdu.pdu_type == bacnet.PDU_ERROR:
        out["pdu"] = "Error"
        if apdu.service == SVC_WRITE_PROPERTY_MULTIPLE:
            t_open = _read_tag(apdu.body, 0)
            if t_open and t_open[1] and t_open[0] == 0 and t_open[2] == 6:
                return _decode_wpm_error(apdu.body, t_open[5], out)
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
    if apdu.service == SVC_READ_PROPERTY_MULTIPLE:
        out["objects"] = decode_rpm_ack(apdu)
    elif apdu.service == SVC_READ_PROPERTY:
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
    specs: list[tuple[int, int, list]],
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
    segmented: bool = True,
) -> bytes:
    """Build a ReadPropertyMultiple NPDU for [(obj_type, instance, [prop, ...]), ...].

    Each `prop` is a property id, or `(property_id, array_index)` for one array element.
    """
    body = bytearray()
    for obj_type, instance, props in specs:
        body += encode_ctx_object_id(0, obj_type, instance)
        body += encode_ctx_open(1)
        for prop in props:
            pid, index = prop if isinstance(prop, tuple) else (prop, None)
            body += encode_ctx_unsigned(0, pid)
            if index is not None:
                body += encode_ctx_unsigned(1, index)
        body += encode_ctx_close(1)
    npdu = b"\x01\x04" + _read_header(segmented) + bytes([invoke_id & 0xFF, SVC_READ_PROPERTY_MULTIPLE]) + bytes(body)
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
            entry: dict = {"property": prop_id}
            t_arr = _read_tag(b, i)
            if t_arr and t_arr[1] and t_arr[0] == 3 and t_arr[2] not in (6, 7):
                entry["array_index"] = int.from_bytes(b[t_arr[3] : t_arr[3] + t_arr[4]], "big")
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
                entry["error"] = f"class={vals[0]} code={vals[1]}"
            else:
                entry["value"] = vals[0] if len(vals) == 1 else vals
            props.append(entry)
        out.append({"object": obj_label, "obj_type": oid >> 22, "instance": oid & 0x3FFFFF, "properties": props})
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


def _encode_typed_value(obj_type: int, prop_id: int, value, value_type: str | None = None) -> bytes:
    vtype = (value_type or "").lower()
    if vtype == "null" or value is None:
        return encode_app_null()
    if vtype == "bool" or isinstance(value, bool):
        return encode_app_bool(bool(value))
    if vtype == "enum" or (not vtype and obj_type in BINARY_TYPES and prop_id == PROP_PRESENT_VALUE):
        return encode_app_enum(int(value))
    if vtype == "unsigned" or (not vtype and obj_type == OBJ_MULTI_STATE_VALUE and prop_id == PROP_PRESENT_VALUE):
        return encode_app_unsigned(int(value))
    if vtype == "string" or isinstance(value, str):
        return encode_app_string(str(value))
    return encode_app_real(float(value))


def build_write_property_multiple(
    writes: list[tuple],
    invoke_id: int = 1,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a WritePropertyMultiple (confirmed service 16) NPDU.

    Each item in `writes` is `(obj_type, instance, prop_id, value, value_type, priority)`.
    """
    grouped: dict[tuple[int, int], list[tuple]] = {}
    for w in writes:
        ot, inst, pid, val, vtype, prio = w
        grouped.setdefault((int(ot), int(inst)), []).append((int(pid), val, vtype, prio))
    body = bytearray()
    for (ot, inst), items in grouped.items():
        body += encode_ctx_object_id(0, ot, inst)
        body += encode_ctx_open(1)
        for pid, val, vtype, prio in items:
            body += encode_ctx_unsigned(0, pid)
            body += encode_ctx_open(2) + _encode_typed_value(ot, pid, val, vtype) + encode_ctx_close(2)
            if prio is not None:
                body += encode_ctx_unsigned(3, int(prio))
        body += encode_ctx_close(1)
    npdu = b"\x01\x04" + bytes([0x00, 0x05, invoke_id & 0xFF, SVC_WRITE_PROPERTY_MULTIPLE]) + bytes(body)
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_read_range(
    obj_type: int,
    instance: int,
    prop_id: int = 131,  # log-buffer
    invoke_id: int = 1,
    *,
    by_position: tuple[int, int] | None = (1, 10),
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a ReadRange (confirmed service 26) NPDU for TrendLog / buffer reads."""
    body = bytearray(encode_ctx_object_id(0, obj_type, instance) + encode_ctx_unsigned(1, prop_id))
    if by_position is not None:
        ref_idx, count = by_position
        # [3] byPosition: ReferenceIndex (Unsigned) + Count (Signed)
        signed_bytes = int(count).to_bytes(2 if abs(int(count)) > 127 else 1, "big", signed=True)
        body += encode_ctx_open(3) + encode_app_unsigned(int(ref_idx)) + _encode_tag_header(3, False, len(signed_bytes)) + signed_bytes + encode_ctx_close(3)
    npdu = b"\x01\x04" + bytes([0x02, 0x75, invoke_id & 0xFF, SVC_READ_RANGE]) + bytes(body)
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_get_event_information(
    invoke_id: int = 1,
    *,
    last_obj: tuple[int, int] | None = None,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a GetEventInformation (confirmed service 29) NPDU."""
    body = encode_ctx_object_id(0, last_obj[0], last_obj[1]) if last_obj is not None else b""
    npdu = b"\x01\x04" + bytes([0x02, 0x75, invoke_id & 0xFF, SVC_GET_EVENT_INFORMATION]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_get_alarm_summary(
    invoke_id: int = 1,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a GetAlarmSummary (confirmed service 3) NPDU."""
    npdu = b"\x01\x04" + bytes([0x02, 0x75, invoke_id & 0xFF, SVC_GET_ALARM_SUMMARY])
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_acknowledge_alarm(
    proc_id: int,
    obj_type: int,
    instance: int,
    event_state: int,
    source_name: str,
    invoke_id: int = 1,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build an AcknowledgeAlarm (confirmed service 0) NPDU."""
    ts_placeholder = encode_ctx_open(0) + bytes([0x09, 0x00]) + encode_ctx_close(0)  # sequenceNumber=0
    body = (
        encode_ctx_unsigned(0, int(proc_id))
        + encode_ctx_object_id(1, int(obj_type), int(instance))
        + encode_ctx_bytes(2, bytes([int(event_state) & 0xFF]))
        + encode_ctx_open(3) + ts_placeholder + encode_ctx_close(3)
        + encode_ctx_bytes(4, b"\x00" + str(source_name).encode("utf-8"))
        + encode_ctx_open(5) + ts_placeholder + encode_ctx_close(5)
    )
    npdu = b"\x01\x04" + bytes([0x00, 0x05, invoke_id & 0xFF, SVC_ACKNOWLEDGE_ALARM]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_reinitialize_device(
    state: int,
    invoke_id: int = 1,
    password: str | None = None,
    *,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a ReinitializeDevice (confirmed service 20) NPDU.

    state: 0=coldstart, 1=warmstart, 2=startbackup, 3=endbackup,
           4=startrestore, 5=endrestore, 6=abortrestore
    """
    if not 0 <= int(state) <= 6:
        raise ValueError(f"invalid reinitialized-state: {state}")
    body = encode_ctx_bytes(0, bytes([int(state)]))
    if password is not None:
        body += encode_ctx_bytes(1, b"\x00" + str(password).encode("utf-8"))
    npdu = b"\x01\x04" + bytes([0x00, 0x05, invoke_id & 0xFF, SVC_REINITIALIZE_DEVICE]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def build_device_comm_control(
    enable_disable: int,
    invoke_id: int = 1,
    *,
    time_duration: int | None = None,
    password: str | None = None,
    dnet: int | None = None,
    dadr: bytes = b"",
) -> bytes:
    """Build a DeviceCommunicationControl (confirmed service 17) NPDU.

    enable_disable: 0=enable, 1=disable, 2=disable-initiation
    """
    if int(enable_disable) not in (0, 1, 2):
        raise ValueError(f"invalid enable-disable value: {enable_disable}")
    body = b""
    if time_duration is not None:
        body += encode_ctx_unsigned(0, int(time_duration))
    body += encode_ctx_bytes(1, bytes([int(enable_disable)]))
    if password is not None:
        body += encode_ctx_bytes(2, b"\x00" + str(password).encode("utf-8"))
    npdu = b"\x01\x04" + bytes([0x00, 0x05, invoke_id & 0xFF, SVC_DEVICE_COMM_CONTROL]) + body
    return bacnet.reroute_npdu(npdu, dnet=dnet, dadr=dadr)


def decode_cov_notification(apdu_body: bytes) -> dict:
    """Decode a Confirmed/Unconfirmed COVNotification body."""
    b = apdu_body
    i = 0
    out: dict = {"process_id": None, "device_instance": None, "object": None, "time_remaining": None, "values": {}}
    while i < len(b):
        t = _read_tag(b, i)
        if t is None:
            break
        tag_num, is_ctx, lvt, val_off, val_len, next_off = t
        if is_ctx and tag_num == 0 and lvt not in (6, 7):
            out["process_id"] = int.from_bytes(b[val_off : val_off + val_len], "big")
            i = next_off
        elif is_ctx and tag_num == 1 and val_len == 4:
            oid = int.from_bytes(b[val_off : val_off + 4], "big")
            out["device_instance"] = oid & 0x3FFFFF
            i = next_off
        elif is_ctx and tag_num == 2 and val_len == 4:
            oid = int.from_bytes(b[val_off : val_off + 4], "big")
            out["object"] = f"{OBJECT_TYPE_NAMES.get(oid >> 22, f'type-{oid >> 22}')},{oid & 0x3FFFFF}"
            i = next_off
        elif is_ctx and tag_num == 3 and lvt not in (6, 7):
            out["time_remaining"] = int.from_bytes(b[val_off : val_off + val_len], "big")
            i = next_off
        elif is_ctx and tag_num == 4 and lvt == 6:
            i = next_off
            while i < len(b):
                tc = _read_tag(b, i)
                if tc is None or (tc[1] and tc[0] == 4 and tc[2] == 7):
                    if tc:
                        i = tc[5]
                    break
                if tc[1] and tc[0] == 0:
                    pid = int.from_bytes(b[tc[3] : tc[3] + tc[4]], "big")
                    i = tc[5]
                    t_open = _read_tag(b, i)
                    if t_open and t_open[1] and t_open[0] == 2 and t_open[2] == 6:
                        i = t_open[5]
                        dv = _decode_app_value(b, i)
                        if dv is not None:
                            out["values"][pid] = dv[1]
                            i = dv[2]
                        t_end = _read_tag(b, i)
                        if t_end and t_end[1] and t_end[0] == 2 and t_end[2] == 7:
                            i = t_end[5]
                    else:
                        i = tc[5]
                else:
                    i = tc[5]
        else:
            i = next_off
    return out


def decode_read_range_ack(apdu_body: bytes) -> dict:
    """Decode a ReadRange ComplexAck body."""
    b = apdu_body
    i = 0
    out: dict = {"object": None, "property": None, "result_flags": [], "item_count": 0, "items": []}
    while i < len(b):
        t = _read_tag(b, i)
        if t is None:
            break
        tag_num, is_ctx, lvt, val_off, val_len, next_off = t
        if is_ctx and tag_num == 0 and val_len == 4:
            oid = int.from_bytes(b[val_off : val_off + 4], "big")
            out["object"] = f"{OBJECT_TYPE_NAMES.get(oid >> 22, f'type-{oid >> 22}')},{oid & 0x3FFFFF}"
            i = next_off
        elif is_ctx and tag_num == 1 and lvt not in (6, 7):
            out["property"] = int.from_bytes(b[val_off : val_off + val_len], "big")
            i = next_off
        elif is_ctx and tag_num == 3 and val_len >= 2:
            unused = b[val_off]
            bits = b[val_off + 1]
            names = ("first_item", "last_item", "more_items")
            out["result_flags"] = [names[k] for k in range(3) if (k < 8 - unused) and (bits & (0x80 >> k))]
            i = next_off
        elif is_ctx and tag_num == 4 and lvt not in (6, 7):
            out["item_count"] = int.from_bytes(b[val_off : val_off + val_len], "big")
            i = next_off
        elif is_ctx and tag_num == 5 and lvt == 6:
            i = next_off
            while i < len(b):
                tc = _read_tag(b, i)
                if tc is None or (tc[1] and tc[0] == 5 and tc[2] == 7):
                    if tc:
                        i = tc[5]
                    break
                dv = _decode_app_value(b, i)
                if dv is None:
                    i = tc[5]
                    continue
                out["items"].append(dv[1])
                i = dv[2]
        else:
            i = next_off
    return out


def decode_event_summary(apdu_body: bytes) -> list[dict]:
    """Decode a GetEventInformation or GetAlarmSummary ComplexAck body."""
    b = apdu_body
    i = 0
    items: list[dict] = []
    # Skip optional opening tag [0] used by GetEventInformation
    t_first = _read_tag(b, i)
    if t_first and t_first[1] and t_first[0] == 0 and t_first[2] == 6:
        i = t_first[5]
    event_state_names = {0: "normal", 1: "fault", 2: "offnormal", 3: "high-limit", 4: "low-limit", 5: "life-safety-alarm"}
    while i < len(b):
        tc = _read_tag(b, i)
        if tc is None or (tc[1] and tc[0] == 0 and tc[2] == 7):
            break
        # Object ID: app tag 12 (GetAlarmSummary) or ctx tag 0 (GetEventInformation)
        if (not tc[1] and tc[0] == 12 and tc[4] == 4) or (tc[1] and tc[0] == 0 and tc[4] == 4):
            oid = int.from_bytes(b[tc[3] : tc[3] + 4], "big")
            entry: dict = {
                "object": f"{OBJECT_TYPE_NAMES.get(oid >> 22, f'type-{oid >> 22}')},{oid & 0x3FFFFF}",
                "obj_type": oid >> 22,
                "instance": oid & 0x3FFFFF,
                "event_state": "unknown",
                "acknowledged": None,
            }
            i = tc[5]
            t_state = _read_tag(b, i)
            if t_state and t_state[4] >= 1 and ((not t_state[1] and t_state[0] == 9) or (t_state[1] and t_state[0] == 1)):
                es = int.from_bytes(b[t_state[3] : t_state[3] + t_state[4]], "big")
                entry["event_state"] = event_state_names.get(es, f"state-{es}")
                i = t_state[5]
            t_ack = _read_tag(b, i)
            if t_ack and t_ack[4] >= 2 and ((not t_ack[1] and t_ack[0] == 8) or (t_ack[1] and t_ack[0] == 2)):
                bits = b[t_ack[3] + 1]
                entry["acknowledged"] = {
                    "to_offnormal": bool(bits & 0x80),
                    "to_fault": bool(bits & 0x40),
                    "to_normal": bool(bits & 0x20),
                }
                i = t_ack[5]
            items.append(entry)
        else:
            i = tc[5]
    return items


def decode_schedule_value(raw: bytes) -> dict:
    """Decode a BACnet Schedule weekly-schedule payload into per-day event lists."""
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    out: dict[str, list[dict]] = {d: [] for d in days}
    i = 0
    day_idx = 0
    while i < len(raw) and day_idx < 7:
        t = _read_tag(raw, i)
        if t is None:
            break
        if t[1] and t[0] == 0 and t[2] == 6:  # opening [0] for a day's SequenceOf TimeValue
            i = t[5]
            events: list[dict] = []
            while i < len(raw):
                tc = _read_tag(raw, i)
                if tc is None:
                    break
                if tc[1] and tc[0] == 0 and tc[2] == 7:
                    i = tc[5]
                    break
                if not tc[1] and tc[0] == 11 and tc[4] == 4:  # Time app tag
                    hh, mm, ss, hs = raw[tc[3] : tc[3] + 4]
                    t_str = f"{hh:02d}:{mm:02d}:{ss:02d}.{hs:02d}"
                    i = tc[5]
                    dv = _decode_app_value(raw, i)
                    if dv is not None:
                        events.append({"time": t_str, "value": dv[1]})
                        i = dv[2]
                else:
                    i = tc[5]
            out[days[day_idx]] = events
            day_idx += 1
        else:
            i = t[5]
    return out


def decode_calendar_value(raw: bytes) -> list[dict]:
    """Decode a BACnet Calendar date-list payload into date/range/weekNday entries."""
    entries: list[dict] = []
    i = 0
    while i < len(raw):
        t = _read_tag(raw, i)
        if t is None:
            break
        tag_num, is_ctx, lvt, val_off, val_len, next_off = t
        if is_ctx and tag_num == 0 and val_len == 4:  # Date
            y, m, d, dow = raw[val_off : val_off + 4]
            entries.append({"type": "date", "year": None if y == 0xFF else 1900 + y, "month": None if m == 0xFF else m, "day": None if d == 0xFF else d, "dow": None if dow == 0xFF else dow})
            i = next_off
        elif is_ctx and tag_num == 1 and lvt == 6:  # DateRange
            i = next_off
            dates: list[str] = []
            while i < len(raw):
                tc = _read_tag(raw, i)
                if tc is None or (tc[1] and tc[0] == 1 and tc[2] == 7):
                    if tc:
                        i = tc[5]
                    break
                if tc[4] == 4:
                    y, m, d, _ = raw[tc[3] : tc[3] + 4]
                    dates.append(f"{'*' if y == 0xFF else 1900 + y}-{m:02d}-{d:02d}")
                i = tc[5]
            entries.append({"type": "date_range", "start": dates[0] if dates else None, "end": dates[1] if len(dates) > 1 else None})
        elif is_ctx and tag_num == 2 and val_len == 3:  # WeekNDay
            m, w, dow = raw[val_off : val_off + 3]
            entries.append({"type": "week_n_day", "month": m, "week": w, "dow": dow})
            i = next_off
        else:
            i = next_off
    return entries
