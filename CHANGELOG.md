# Changelog

All notable changes to BACnetTools will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-21

### Added
- **Commissioning Safety & QOL**:
  - Override Safety Ledger (`ledger.py`) with `/api/ledger`, `/api/ledger.csv`, and one-click `/api/ledger/release-all`.
  - Server-side Read-Only Safe Mode (`--read-only` on `ui`, `mstp serve`, `ip serve`, `shell`; HTTP 403 enforcement via `/api/safe-mode`).
  - Site Profiles persistence (`profiles.py`, `bacnet-tools profile`, `/api/profiles`).
  - Declarative Commissioning Checklists (`checklist.py`, `checklist_runner.py`, `bacnet-tools checklist`) with HTML/CSV reporting.
  - Continuous headless trend logger (`bacnet-tools ip log`) with CSV/JSONL output and row-based file rotation.
  - Interactive REPL shell (`bacnet-tools shell`) with target context, override ledger, and safe mode.
- **Protocol & Service Coverage**:
  - Expanded ASHRAE Vendor ID Registry (`vendors.py`, 200+ vendors).
  - `WritePropertyMultiple` (WPM) client builder/CLI and `VirtualDevice` handler.
  - Live COV streaming (`ip cov --listen --duration`) with auto-renewal and unsubscribe on exit.
  - `ReadRange` (`ip trend`), `GetEventInformation` / `GetAlarmSummary` (`ip alarms`), `AcknowledgeAlarm` (`ip ack-alarm`), `ReinitializeDevice` (`ip reinit --yes`), `DeviceCommunicationControl` (`ip dcc --yes`).
  - BBMD admin codecs and CLI (`Write-BDT`, `Delete-FDT-Entry` with `--yes` guard).
  - Pure decoders for `COVNotification`, `ReadRangeAck`, `EventSummary`, `Schedule`, and `Calendar`.
  - MS/TP CLI object-browser parity (`mstp scan`, `mstp points`, `mstp get`, `mstp set`, `mstp release`).
- **Diagnostics & Web UI Upgrades**:
  - Network Topology builder & BBMD auditor (`topology.py`, `ip topology`, `/api/ip/topology`) with Mermaid and inline SVG output.
  - Deep findings: MS/TP `max-master-waste` and BACnet/IP `who-is-storm`.
  - Server-Sent Events (`/api/frames/stream`) with graceful polling fallback.
  - Before/After Capture Compare in Capture Analyzer (`/api/analyze/compare`).
  - Siemens APOGEE P1/P2 analyzer and port scanner panel in Tools & Diagnostics (`/api/siemens/*`).
- **Packaging, CI & Reliability**:
  - Portable single-file zipapp builder (`scripts/build_zipapp.py` -> `dist/bacnet-tools.pyz`).
  - Tag-triggered GitHub Release & PyPI publish workflow (`.github/workflows/release.yml`).
  - De-flaked `test_mstp_sync_browser_and_web_api`.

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
