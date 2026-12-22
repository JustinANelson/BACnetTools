"""Foreign-device registration with a BBMD (pure state machine; callers supply the time and the socket)."""

from __future__ import annotations

from .bvlc import BVLC_RESULT, DEFAULT_BIP_PORT, BipPacket, encode_register_foreign_device

RESULT_OK = 0x0000
RESULT_REGISTER_NAK = 0x0030
RESULT_DISTRIBUTE_NAK = 0x0060


def parse_bbmd(text: object) -> tuple[str, int] | None:
    """Parse `IP[:PORT]`; None if blank."""
    ip, _, port = str(text or "").strip().partition(":")
    return (ip.strip(), int(port) if port else DEFAULT_BIP_PORT) if ip else None


class ForeignDeviceRegistration:
    """Keeps one registration alive: renews at half its time-to-live and retries while unanswered.

    Send whatever `poll` returns to `bbmd`, and pass every received packet to `on_packet`.
    """

    def __init__(self, bbmd: tuple[str, int], ttl_s: int = 60, retry_s: float = 5.0):
        self.bbmd = bbmd
        self.ttl_s = ttl_s
        self.retry_s = retry_s
        self.state = "registering"  # or "registered", "refused", "no answer"
        self._next_send = float("-inf")
        self._expires: float | None = None
        self._unanswered = 0

    def poll(self, now: float) -> bytes | None:
        """Return a registration message when one is due."""
        if self._expires is not None and now >= self._expires:
            self._expires = None
        if now < self._next_send:
            return None
        if self._unanswered >= 2 and self._expires is None and self.state != "refused":
            self.state = "no answer"
        self._unanswered += 1
        self._next_send = now + self.retry_s
        return encode_register_foreign_device(self.ttl_s)

    def on_packet(self, pkt: BipPacket, now: float) -> None:
        if pkt.bvlc_function != BVLC_RESULT or not pkt.bvlc_ok or (pkt.src_ip, pkt.src_port) != self.bbmd:
            return
        code = (pkt.bvlc_detail or {}).get("result_code")
        if code == RESULT_OK:
            self.state = "registered"
            self._unanswered = 0
            self._next_send = now + self.ttl_s / 2
            self._expires = now + self.ttl_s
        elif code == RESULT_REGISTER_NAK:
            self.state = "refused"
            self._expires = None
            self._next_send = now + self.ttl_s / 2
        elif code == RESULT_DISTRIBUTE_NAK:  # the BBMD no longer knows us, e.g. after a restart
            self.state = "registering"
            self._expires = None
            self._next_send = now

    @property
    def problem(self) -> str | None:
        """A user-facing explanation when broadcasts are not reaching us."""
        name = f"BBMD {self.bbmd[0]}:{self.bbmd[1]}"
        if self.state == "refused":
            return f"{name} refused foreign-device registration"
        if self.state == "no answer":
            return f"{name} is not answering foreign-device registration"
        return None
