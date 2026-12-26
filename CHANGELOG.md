# Changelog

All notable changes to BACnetTools will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Team jobs** (**Team** in Point Checkout): share a job through a folder that Dropbox or Google Drive syncs. Everyone works on their own copy, with or without a network, and **Sync** exchanges results, issues, checklists, tests, airflows, snapshots, trends and settings. No shared file ever has two writers.
- One computer at a time keeps the points list, and another can take it over. A result recorded against an old address, unit or range shows **Retest** once the copies are synced.
- If two people change the same setting before syncing, both versions are shown and one is chosen for everyone. Notes on the same issue are all kept.
- A dated backup of the job is kept from before the first sync of each day, in `jobs/backups`.
- **Restart a controller** (**Controllers** in Point Checkout): after a warning, BACnetTools sends a warm start and watches until the controller answers again, or says that it did not come back. If the controller wants a BACnet password, you are asked for it. The password is kept in memory for that controller only and is never saved.
- **Site data check**: `scripts/check_site_data.py` refuses job files, captures, points lists, reports and private words before they are committed. It runs in the verification gate, and before each commit with `git config core.hooksPath .githooks`.

### Changed
- Version 0.7 and older cannot open a shared job, so everyone on a team needs this version. Jobs that are not shared still open in older versions.

### Fixed
- `ip reinit` no longer repeats an unanswered request, which could restart a controller twice.

## [0.7.0] - 2026-12-25

### Added
- **Timed overrides**: choose 2 minutes, 30 minutes, 2 hours, 8 hours or your own time when you command a point, and it is released by itself. Works in Point Checkout, balancing, group control, the workbench, the shell (`set ao 1 100 for 30`) and the command line (`set ... --minutes 30`). The time left is shown wherever overrides are listed. A release that fails is tried again until it works.

### Changed
- **New look** for both apps and the printed reports: grey, ink and yellow with square shapes, connected panes instead of separate cards, and live values shown like a meter display. Orange always means a point is overridden.
- Point Checkout tabs follow the order of the work and stay on one row, which scrolls sideways on a phone. The workbench menu is now a row of tabs too.

### Fixed
- A typing mistake in the shell no longer closes it.

## [0.6.0] - 2026-12-22

### Added
- **Functional tests** (**Tests** in Point Checkout): build a test from steps that command points, wait, check readings and ask you questions. Tests use point names, so one test runs on every controller that has those points, on one or on many in turn. Edit, duplicate, or copy them from another job; two examples are included.
- Every point a test commands is released when it ends, fails, is stopped, or the program closes normally. A test does not start if a point it commands is already overridden at priority 8.
- Test results are kept in the job file with every step, and show **Retest** after the steps, addresses or units change. CSV exports for current results and full history.

- **Air balancing** in Point Checkout: enter design airflows, drive each VAV box to its maximum or minimum, and record what you measured. Results are judged against the design and the controller's own reading, with a suggested flow factor. As-found and final results go in the report and a CSV.
- **Automatic VAV tests** in Point Checkout: drive the damper and reheat valve on many boxes, a few at a time, and check position, airflow and discharge air against limits you can change. In automatic, each box also has to hold its own airflow setpoint. Failures raise issues, results go in the report and a CSV, and every box is released afterwards.
- **Match points**: match each vendor's point names to an editable list of generic points with Haystack-style tags, once per name instead of once per box. Common names are suggested, and an LLM can do a first pass by copy and paste. Balancing, group control and the VAV tests all use it, so one job can mix vendors.
- **Mark a test by hand**: give a functional test or VAV test a pass, fail or N/A with a reason, without running it. The report and CSVs show it was marked by hand.
- **Group control** in Point Checkout, for air and water balancing: a live table of damper command and position, airflow, reheat and perimeter valves, discharge air and room temperatures for every VAV box. Command dampers and valves on the boxes you select, hold several points together, and change a value without releasing it first. Everything is released when the time is up, when you stop it, or when the program closes.
- **Startup checklists** in Point Checkout: track each unit from installation to handoff, including work done in the manufacturer's tool. Mark one unit or many at once, limit a checklist to an equipment type, include equipment with no points, and copy checklists between jobs. A problem raises an issue.
- **EDE import**: the points list import reads EDE files exported from vendor tools, and translates object types and units.
- **Points lists from live controllers**: controllers found on the network but missing from the list can be added with their points.
- **Controller inventory**: model, firmware, application version and status for every controller, with notes on ones that are silent or have a different version from the rest.
- **Roadmap** toward the features of popular OEM and commissioning tools: `docs/ROADMAP.md`.
- **Issues** in Point Checkout: a failed point or test raises an issue, and passing it closes the issue. You can also add your own, assign them, mark them ready to recheck, and export them. Failures already in older job files are brought in.
- **Snapshots**: record every point on the controllers you choose, then compare two snapshots. Changed settings, setpoints and overrides are listed apart from normal movement of inputs and outputs.
- **Trends**: record up to 12 points on a schedule for up to 7 days, with a chart for each point and CSV export.
- **Commissioning report**: one page to print, save as PDF or email, with what is outstanding, issues, checkout results, functional tests, the before and after comparison, trends and signature lines. Recorded sign-offs note what state the job was in and whether it has changed since.

### Fixed
- **MS/TP**: when two devices started using a quiet trunk at the same moment, both could keep polling and never join. BACnetTools now backs off when it hears another device, as the standard requires.
- **Page layout**: cards on Discover & Points, Capture Analyzer and Tools were squashed into small scrolling strips, and some (Siemens tools, capture compare) could hardly be seen.
- Phones and tablets get a proper layout, with the session buttons still available.
- Panels meant to be hidden were showing: the empty topology map, the bench controller note, and **Change job** before a job is open.
- Button text is readable in dark mode, long findings wrap, and the session dialog shows only the settings its mode uses.
- **Live Traffic**: frames were listed again each time the stream reconnected, **Hide token / PFM** did not hide them, and switching sessions could leave the list empty.
- Capture compare showed units in the Delta column for MS/TP, and values in the wrong columns for BACnet/IP.

## [0.5.0] - 2026-12-22

### Added
- **Point Checkout** (`/job` in the web UI): one job file per building, with a points list, guided point-to-point checkout, progress by controller and CSV results. BACnet/IP only, including controllers behind a router.
- **Points list revisions**: import a CSV or paste from Excel, preview every change, then apply it. Results stay with their points, and tested points whose address, units, range or controller changed are flagged for retest.
- Compare a controller with the points list, and copy one controller's points to others.

### Fixed
- Selecting a controller behind an MS/TP router in **Discover & Points** could address the wrong MAC: its hex address was read as decimal, so MAC 16 (`10` in hex) became MAC 10.

## [0.4.0] - 2026-12-22

### Added
- **Portable Windows download**: `BACnetTools-Portable-win64.zip` includes Python, so it runs from any folder or USB stick with nothing to install. Unzip it and double-click `BACnetTools.bat`.
- **MS/TP extended frames** (up to 1497-octet NPDUs) are decoded, analyzed and sent. They used to be counted as header CRC errors, which made healthy newer devices look like wiring faults.
- Captures made with `tcpdump -i any` on Linux (SLL2) open.
- `ip monitor`, `ip serve` and the web UI's UDP listener accept a BBMD and stay registered with it, so broadcasts from other subnets keep arriving. Problems show as the session error.

### Changed
- **Python 3.11 or newer is required**; 3.10 reached end of life in October 2026.
- **Walks are much faster**: object lists and values are read in batches sized to the device, on BACnet/IP and MS/TP. A 300-point controller takes about 50 requests instead of 345. Devices that refuse batches are still read one property at a time.
- MS/TP walks include units.
- Discovery through a BBMD fails with a clear message if the BBMD refuses or does not answer, instead of finding nothing.

### Fixed
- The web UI works from `bacnet-tools.pyz`; its pages failed to load.
- The virtual device answers requests from behind a router, ignores requests addressed to other networks, and aborts a reply that is larger than the client accepts.
- Long MS/TP frames at low baud rates are no longer abandoned part-way, and the active node no longer transmits over a reply that is still arriving.
- A walk stops waiting for a device that has gone silent, and reports the rest as unread.

## [0.3.1] - 2026-12-22

Released as part of 0.4.0.

### Security
- The web server refuses requests with an unrecognized `Host` or a foreign `Origin`, and POST/DELETE now need the per-run token from `GET /api/token` in an `X-BACnet-Token` header. **Scripts that call the web API must send this header.**

### Fixed
- **Override ledger**:
  - A write without a priority is recorded at priority 16, where BACnet applies it, so Release All really releases it.
  - Releasing a single point clears its ledger entry, in the web UI and the shell.
  - WritePropertyMultiple writes are tracked, including those applied before a failed one.
  - Out-of-service is restored by Release All. Unanswered and queued writes are tracked as unconfirmed.
  - The ledger is saved to `~/.bacnet_tools/ledger.db` and shared by the web UI and shell. Overrides from earlier sessions are released only when named explicitly.
  - The shell accepts `release-all` as well as `release_all`, and `set` sends numbers as numbers instead of text that controllers reject.
- **Client data integrity**:
  - A lost segment is requested again, or the read fails; it is no longer skipped.
  - ReadRange and alarm queries accept segmented replies.
  - Replies are accepted only from the addressed device, and only for the requested service.
  - Walks and snapshots retry missing points and report `complete` and `warnings`.
  - `ip cov --listen` fails if the device refuses the subscription or stops answering renewals.
  - Segment and COV acknowledgements reach devices behind routers.
  - UCS-2, UCS-4 and DBCS text decodes correctly.
  - WritePropertyMultiple errors show the error class, code, and first failed write.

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
