"""Canned BACnet/IP simulation scenarios (pure)."""

from __future__ import annotations

from .sim import BipSimConfig, BipSimNode


def bip_clean(seed: int = 1, duration_s: float = 60.0) -> BipSimConfig:
    return BipSimConfig(
        nodes=[
            BipSimNode("192.168.10.21", 2001, vendor_id=7, reply_ms=6.0),
            BipSimNode("192.168.10.22", 2002, vendor_id=7, reply_ms=8.0),
            BipSimNode("192.168.10.23", 2003, vendor_id=36, reply_ms=12.0),
            BipSimNode("192.168.10.24", 2004, vendor_id=129, reply_ms=10.0),
        ],
        duration_s=duration_s,
        poll_interval_s=1.0,
        seed=seed,
    )


def bip_broadcast_storm(seed: int = 1, duration_s: float = 60.0) -> BipSimConfig:
    return BipSimConfig(
        nodes=[
            BipSimNode("192.168.10.21", 2001, vendor_id=7, reply_ms=10.0),
            BipSimNode("192.168.10.22", 2002, vendor_id=2, reply_ms=340.0),
            BipSimNode("192.168.10.23", 2003, vendor_id=36, reply_ms=18.0),
        ],
        duration_s=duration_s,
        poll_interval_s=1.0,
        whois_burst_pps=25.0,
        duplicate_instance_ip="192.168.10.99",
        seed=seed,
    )


def bip_bbmd_trouble(seed: int = 1, duration_s: float = 60.0) -> BipSimConfig:
    return BipSimConfig(
        nodes=[
            BipSimNode("192.168.10.21", 2001, vendor_id=7, reply_ms=12.0),
            BipSimNode("192.168.10.22", 2002, vendor_id=2, reply_ms=25.0, error_rate=0.25, drop_rate=0.35),
        ],
        bbmd_ip="192.168.10.2",
        fdr_nak_count=3,
        duration_s=duration_s,
        poll_interval_s=1.0,
        seed=seed,
    )


BIP_SCENARIOS = {
    "bip-clean": bip_clean,
    "bip-broadcast-storm": bip_broadcast_storm,
    "bip-bbmd-trouble": bip_bbmd_trouble,
}
