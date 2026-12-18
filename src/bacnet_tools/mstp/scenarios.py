"""Canned simulator scenarios for demos, tests and tool validation."""

from __future__ import annotations

from .sim import SimConfig, SimNode

SIEMENS = 7
TRANE = 2
OTHER_VENDOR = 140  # stand-in third-party ID; label via --vendor-map


def _controllers(macs, **kw) -> list[SimNode]:
    return [SimNode(m, vendor_id=SIEMENS, request_prob=0.25, targets=(30, 31, 32), max_info_frames=2, **kw) for m in macs]


def siemens_only(seed: int = 1, duration_s: float = 120.0) -> SimConfig:
    """Floor trunk: 4 Siemens supervisory masters (PXC/DXR-like) polling 3 TEC-like masters."""
    nodes = _controllers((1, 2, 3, 4))
    nodes += [SimNode(m, vendor_id=SIEMENS, reply_delay_ms=5.0, max_info_frames=2) for m in (30, 31, 32)]
    return SimConfig(nodes=nodes, duration_s=duration_s, seed=seed, max_master=40)


def mixed_vendor(seed: int = 1, duration_s: float = 120.0) -> SimConfig:
    """Same trunk with slow third-party VAV controllers that postpone replies and one flaky node."""
    nodes = _controllers((1, 2, 3, 4))
    nodes += [SimNode(30, vendor_id=SIEMENS, reply_delay_ms=5.0, max_info_frames=2)]
    nodes += [
        SimNode(31, vendor_id=TRANE, reply_delay_ms=25.0, postpone_prob=0.7, postponed_extra_ms=40.0,
                turnaround_ms=6.0, extra_hold_ms=8.0, max_info_frames=3),
        SimNode(32, vendor_id=OTHER_VENDOR, reply_delay_ms=15.0, postpone_prob=0.4, postponed_extra_ms=20.0,
                turnaround_ms=4.0, corrupt_prob=0.03, max_info_frames=3,
                absent=((duration_s * 0.4, duration_s * 0.5),)),
    ]
    return SimConfig(nodes=nodes, duration_s=duration_s, seed=seed, max_master=127,
                     token_loss_at_s=(duration_s * 0.7,))


SCENARIOS = {"siemens-only": siemens_only, "mixed-vendor": mixed_vendor}
