# Changelog

All notable changes to BACnetTools will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-21

### Added
- **Initial public open-source release** under the MIT License.
- **BACnet/IP (Annex J BVLC/UDP) Suite**:
  - BVLC codec (`0x00`–`0x0B`), Ethernet/VLAN/Raw/SLL/Null pcap/pcapng extraction, and Ethernet/IPv4/UDP pcap export.
  - Capture analysis covering duplicate device instances, BVLC NAKs, broadcast storms, unanswered requests, and application latency.
  - Seeded simulators (`bip-clean`, `bip-broadcast-storm`, `bip-bbmd-trouble`) and capture comparison.
  - UDP client (`discover`, `read`, `write`, `walk`, `bdt`, `fdt`) with routed `DNET`/`DADR` support.
  - Live UDP / virtual-LAN monitor and virtual BACnet/IP device.
- **BACnet MS/TP (RS-485) Suite**:
  - Annex G CRCs, frame codec, stream framer, pcap/pcapng I/O (linktype 165).
  - Analysis for token passing, PFM, DER, CRC errors, and vendor grouping.
  - Seeded simulators (`siemens-only`, `mixed-vendor`, etc.) and capture comparison.
  - Live serial monitor, active `MstpMasterNode`, and virtual MS/TP device (optional `pyserial` dependency).
- **Siemens APOGEE P1 (FLN) & P2 (BLN/ALN) Tooling**:
  - Pure protocol modules (`siemens/p1`, `siemens/p2`) and transport adapters.
- **Field Workbench Web UI & CLI**:
  - Unified local web workbench (`bacnet_tools ui --open` / `BACnetTools.bat`) and field-tech shortcuts (`scan`, `points`, `get`, `set`, `release`).
  - Portable HTML reports and JSON snapshots.
- **Pure-Python Architecture**:
  - Zero required runtime dependencies (Python 3.10+ standard library only).
  - Automated architecture boundary checks (`tests/test_integration.py::ArchitectureTests`).
- **Repository Documentation & CI**:
  - Added `LICENSE` (MIT), `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, updated `README.md` and `pyproject.toml`, and GitHub Actions CI workflow (`.github/workflows/ci.yml`).
