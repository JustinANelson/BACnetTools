"""Serial port discovery and zero-dependency Windows Win32 COM port adapter.

Allows MS/TP capture and active device operation on locked-down Windows machines
without `pyserial` or administrator privileges (uses pyserial when available,
and falls back to `kernel32.dll` via stdlib `ctypes` on Windows).
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

from .framer import StreamFramer


def has_pyserial() -> bool:
    return importlib.util.find_spec("serial") is not None


def list_serial_ports() -> list[dict]:
    """Return available serial ports as [{device, description, hwid}]."""
    if has_pyserial():
        from serial.tools import list_ports  # type: ignore

        return [
            {
                "device": p.device,
                "description": p.description or "",
                "hwid": p.hwid or "",
            }
            for p in sorted(list_ports.comports(), key=lambda x: x.device)
        ]

    if sys.platform == "win32":
        import winreg

        ports: list[dict] = []
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                idx = 0
                while True:
                    try:
                        name, dev, _ = winreg.EnumValue(key, idx)
                        ports.append({"device": str(dev), "description": str(name), "hwid": ""})
                        idx += 1
                    except OSError:
                        break
        except OSError:
            pass
        return sorted(ports, key=lambda p: p["device"])

    # POSIX fallback without pyserial
    out: list[dict] = []
    dev_dir = Path("/dev")
    if dev_dir.exists():
        for pat in ("ttyUSB*", "ttyACM*", "cu.usb*", "ttyS*"):
            for p in sorted(dev_dir.glob(pat)):
                out.append({"device": str(p), "description": p.name, "hwid": ""})
    return out


class Win32Serial:
    """Minimal 8N1 serial port adapter using Win32 kernel32.dll via ctypes."""

    def __init__(self, port: str, baud: int = 38400, timeout: float = 0.005):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.port = port
        self.baud = baud
        self._handle = None

        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        OPEN_EXISTING = 3
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class DCB(ctypes.Structure):
            _fields_ = [
                ("DCBlength", wintypes.DWORD),
                ("BaudRate", wintypes.DWORD),
                ("fBinary", wintypes.DWORD, 1),
                ("fParity", wintypes.DWORD, 1),
                ("fOutxCtsFlow", wintypes.DWORD, 1),
                ("fOutxDsrFlow", wintypes.DWORD, 1),
                ("fDtrControl", wintypes.DWORD, 2),
                ("fDsrSensitivity", wintypes.DWORD, 1),
                ("fTXContinueOnXoff", wintypes.DWORD, 1),
                ("fOutX", wintypes.DWORD, 1),
                ("fInX", wintypes.DWORD, 1),
                ("fErrorChar", wintypes.DWORD, 1),
                ("fNull", wintypes.DWORD, 1),
                ("fRtsControl", wintypes.DWORD, 2),
                ("fAbortOnError", wintypes.DWORD, 1),
                ("fDummy2", wintypes.DWORD, 17),
                ("wReserved", wintypes.WORD),
                ("XonLim", wintypes.WORD),
                ("XoffLim", wintypes.WORD),
                ("ByteSize", wintypes.BYTE),
                ("Parity", wintypes.BYTE),
                ("StopBits", wintypes.BYTE),
                ("XonChar", ctypes.c_char),
                ("XoffChar", ctypes.c_char),
                ("ErrorChar", ctypes.c_char),
                ("EofChar", ctypes.c_char),
                ("EvtChar", ctypes.c_char),
                ("wReserved1", wintypes.WORD),
            ]

        class COMMTIMEOUTS(ctypes.Structure):
            _fields_ = [
                ("ReadIntervalTimeout", wintypes.DWORD),
                ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
                ("ReadTotalTimeoutConstant", wintypes.DWORD),
                ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
                ("WriteTotalTimeoutConstant", wintypes.DWORD),
            ]

        self._k32.CreateFileW.restype = wintypes.HANDLE
        self._k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        self._k32.GetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(DCB)]
        self._k32.SetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(DCB)]
        self._k32.SetCommTimeouts.argtypes = [wintypes.HANDLE, ctypes.POINTER(COMMTIMEOUTS)]
        self._k32.SetupComm.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
        self._k32.ReadFile.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        self._k32.WriteFile.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        class COMSTAT(ctypes.Structure):
            _fields_ = [
                ("fFlags", wintypes.DWORD),
                ("cbInQue", wintypes.DWORD),
                ("cbOutQue", wintypes.DWORD),
            ]

        self._COMSTAT = COMSTAT
        self._k32.ClearCommError.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(COMSTAT),
        ]
        self._k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]

        dev_path = port if port.startswith("\\\\.\\") else f"\\\\.\\{port}"
        h = self._k32.CreateFileW(dev_path, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if h == INVALID_HANDLE_VALUE or not h:
            err = ctypes.get_last_error()
            raise OSError(err, f"failed to open serial port {port}: WinError {err}")
        self._handle = h

        try:
            self._k32.SetupComm(h, 4096, 4096)
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            if not self._k32.GetCommState(h, ctypes.byref(dcb)):
                raise OSError(ctypes.get_last_error(), f"GetCommState failed on {port}")
            dcb.BaudRate = int(baud)
            dcb.fBinary = 1
            dcb.fParity = 0
            dcb.ByteSize = 8
            dcb.Parity = 0  # NOPARITY
            dcb.StopBits = 0  # ONESTOPBIT
            if not self._k32.SetCommState(h, ctypes.byref(dcb)):
                raise OSError(ctypes.get_last_error(), f"SetCommState({baud}) failed on {port}")

            to = COMMTIMEOUTS()
            ms = max(1, int(timeout * 1000))
            to.ReadIntervalTimeout = 0xFFFFFFFF
            to.ReadTotalTimeoutMultiplier = 0xFFFFFFFF
            to.ReadTotalTimeoutConstant = ms
            to.WriteTotalTimeoutMultiplier = 0
            to.WriteTotalTimeoutConstant = 1000
            if not self._k32.SetCommTimeouts(h, ctypes.byref(to)):
                raise OSError(ctypes.get_last_error(), f"SetCommTimeouts failed on {port}")
        except Exception:
            self.close()
            raise

    @property
    def in_waiting(self) -> int:
        if not self._handle:
            return 0
        errs = self._ctypes.wintypes.DWORD(0)
        stat = self._COMSTAT()
        if not self._k32.ClearCommError(self._handle, self._ctypes.byref(errs), self._ctypes.byref(stat)):
            return 0
        return int(stat.cbInQue)

    def read(self, size: int = 1) -> bytes:
        if not self._handle:
            return b""
        buf = self._ctypes.create_string_buffer(size)
        got = self._ctypes.wintypes.DWORD(0)
        ok = self._k32.ReadFile(self._handle, buf, size, self._ctypes.byref(got), None)
        if not ok:
            raise OSError(self._ctypes.get_last_error(), f"ReadFile failed on {self.port}")
        return buf.raw[: got.value]

    def write(self, data: bytes) -> int:
        if not self._handle:
            return 0
        written = self._ctypes.wintypes.DWORD(0)
        ok = self._k32.WriteFile(self._handle, data, len(data), self._ctypes.byref(written), None)
        if not ok:
            raise OSError(self._ctypes.get_last_error(), f"WriteFile failed on {self.port}")
        return int(written.value)

    def flush(self) -> None:
        if self._handle:
            self._k32.FlushFileBuffers(self._handle)

    def close(self) -> None:
        if self._handle:
            self._k32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def open_serial_port(port: str, baud: int = 38400, timeout: float = 0.005):
    """Open a serial port using pyserial if installed, else Win32Serial on Windows."""
    if has_pyserial():
        import serial  # type: ignore

        return serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1, timeout=timeout)
    if sys.platform == "win32":
        return Win32Serial(port, baud=baud, timeout=timeout)
    raise SystemExit("pyserial is required on this platform: pip install --user pyserial")


def detect_baud(
    port: str,
    bauds: tuple[int, ...] = (4800, 9600, 19200, 38400, 76800, 115200),
    sample_s: float = 1.2,
) -> list[dict]:
    """Sample an MS/TP RS-485 port across candidate baud rates and rank them."""
    results: list[dict] = []
    for baud in bauds:
        framer = StreamFramer()
        total_bytes = 0
        valid_frames = 0
        hdr_err = 0
        data_err = 0
        with open_serial_port(port, baud=baud, timeout=0.02) as ser:
            deadline = time.monotonic() + sample_s
            while time.monotonic() < deadline:
                chunk = ser.read(256)
                if not chunk:
                    continue
                total_bytes += len(chunk)
                for f in framer.feed(time.monotonic_ns(), chunk):
                    if not f.header_crc_ok:
                        hdr_err += 1
                    elif not f.data_crc_ok:
                        data_err += 1
                    else:
                        valid_frames += 1
        results.append({
            "baud": baud,
            "bytes": total_bytes,
            "valid_frames": valid_frames,
            "header_crc_errors": hdr_err,
            "data_crc_errors": data_err,
            "noise_bytes": framer.stats.noise_bytes,
            "p1_candidate": bool(baud == 4800 and valid_frames == 0 and total_bytes >= 16),
        })
    results.sort(key=lambda r: (-r["valid_frames"], r["header_crc_errors"] + r["data_crc_errors"], r["noise_bytes"]))
    return results
