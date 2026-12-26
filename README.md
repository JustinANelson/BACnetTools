# BACnetTools

[![CI](https://github.com/JustinANelson/BACnetTools/actions/workflows/ci.yml/badge.svg)](https://github.com/JustinANelson/BACnetTools/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

Full **BACnet/IP** (Annex J BVLC/UDP) and **BACnet MS/TP** (RS-485) tooling suite:
capture, analyze, compare, live web/terminal monitor, client discovery/read/write/walk,
and active virtual BACnet devices.

Pure Python (3.11+), **standard library only**. `pyserial` is optional and needed only for live RS-485 MS/TP serial capture/device commands.

## Features

- **BACnet/IP (Annex J BVLC/UDP)**: BVLC codec (`0x00`–`0x0B`), Ethernet/VLAN/Raw/SLL/SLL2/Null pcap/pcapng parsing and pcap export, analysis (duplicate device instances, BVLC NAKs, broadcast storms, unanswered requests, app latency), UDP client (`discover`, `read`, `write`, `walk`, `bdt`, `fdt` with routed `DNET`/`DADR` support), and live UDP/virtual-LAN monitor & virtual device.
- **BACnet MS/TP (RS-485)**: Annex G CRCs, frame codec, stream framer, pcap/pcapng I/O (linktype 165), token/PFM/DER/CRC/vendor-group analysis, live serial monitor, and active `MstpMasterNode` + `VirtualDevice`.
- **Siemens APOGEE P1 & P2**: Protocol parsing and adapters for Siemens P1 (FLN) and P2 (BLN/ALN) networks.
- **Field Workbench Web UI**: Local browser-based workbench (`ui --open` or `BACnetTools.bat`) with portable HTML reports and JSON snapshots.
- **Point Checkout**: one job file per building, points lists you can revise and re-import from Excel, guided point-to-point checkout with retest flags, startup checklists, EDE import from vendor tools, points lists read from live controllers, vendor point names matched to generic points, automatic VAV damper and reheat valve tests, VAV air balancing, group control of dampers and heating valves with live readings, reusable functional tests that release what they command, an issues list, before/after snapshots, trends, a printable commissioning report with sign-off, and CSV exports. Several techs can share a job through a Dropbox or Google Drive folder.
- **Field Commissioning & Workbench UI**: Override safety ledger with one-click Release All & CSV audit export, server-side `--read-only` safe mode, saved site profiles, declarative commissioning checklists, interactive REPL (`shell`), SSE live traffic streaming, before/after capture compare, Mermaid/SVG network topology maps, Siemens P1/P2 UI panel, and portable `.pyz` zipapp build (`python scripts/build_zipapp.py`).
- **Seeded Simulators & Comparison**: Deterministic synthetic captures (`siemens-only`, `mixed-vendor`, `bip-clean`, `bip-broadcast-storm`, `bip-bbmd-trouble`) for hardware-free testing, training, and side-by-side capture diffs.

## Installation

**Windows, nothing to install:** download `BACnetTools-Portable-win64.zip` from the [latest release](https://github.com/JustinANelson/BACnetTools/releases/latest), unzip it, and double-click `BACnetTools.bat`. Python is included.

From source:

```bash
git clone https://github.com/JustinANelson/BACnetTools.git
cd BACnetTools

# Editable install (zero runtime dependencies)
pip install -e .

# Optional: live RS-485 MS/TP serial capture / device support
pip install -e ".[capture]"

# Optional: development tools (ruff)
pip install -e ".[dev]"
```

Or run directly from the checkout without installing:

```powershell
# PowerShell
$env:PYTHONPATH = "src"
python -m bacnet_tools --help
```

```bash
# POSIX / bash
PYTHONPATH=src python -m bacnet_tools --help
```

## Quickstart

```powershell
# PowerShell (omit PYTHONPATH step if installed via pip)
$env:PYTHONPATH = "src"

# Launch the Field Workbench UI (or double-click BACnetTools.bat on Windows)
python -m bacnet_tools ui --open

# Field-tech 5-command shortcuts
python -m bacnet_tools scan
python -m bacnet_tools points 192.168.10.21
python -m bacnet_tools get 192.168.10.21 ai 1
python -m bacnet_tools set 192.168.10.21 av 1 72.5
python -m bacnet_tools release 192.168.10.21 av 1

# 1. Analyze any Wireshark capture (auto-detects MS/TP linktype 165 or BACnet/IP Ethernet/VLAN/Raw)
python -m bacnet_tools analyze capture.pcapng --json out.json

# 2. Try seeded synthetic captures (no hardware needed)
python -m bacnet_tools simulate --scenario siemens-only --out mstp_a.pcap
python -m bacnet_tools simulate --scenario mixed-vendor --out mstp_b.pcap
python -m bacnet_tools compare mstp_a.pcap mstp_b.pcap

python -m bacnet_tools simulate --scenario bip-clean --out bip_a.pcap
python -m bacnet_tools simulate --scenario bip-broadcast-storm --out bip_b.pcap
python -m bacnet_tools compare bip_a.pcap bip_b.pcap

# 3. BACnet/IP client operations
python -m bacnet_tools ip discover
python -m bacnet_tools ip read 192.168.10.21 analog-input 1
python -m bacnet_tools ip write 192.168.10.21 analog-value 1 72.5
python -m bacnet_tools ip walk 192.168.10.21
python -m bacnet_tools ip bdt 192.168.10.2

# 4. Live web UI & virtual devices
python -m bacnet_tools mstp serve --port COM3 --baud 38400 --open
python -m bacnet_tools mstp device --sim-peers --mac 120 --open
python -m bacnet_tools ip serve --port 47808 --open
python -m bacnet_tools ip device --sim-peers --open

# 5. Verification gate
python scripts/check.py
```

```bash
# POSIX / bash equivalent
PYTHONPATH=src python -m bacnet_tools ui --open
PYTHONPATH=src python -m bacnet_tools analyze capture.pcapng --json out.json
PYTHONPATH=src python -m bacnet_tools simulate --scenario bip-clean --out bip_a.pcap
PYTHONPATH=src python -m bacnet_tools simulate --scenario bip-broadcast-storm --out bip_b.pcap
PYTHONPATH=src python -m bacnet_tools compare bip_a.pcap bip_b.pcap
python scripts/check.py
```

## Field Safety Notice

Active commands (`set`, `release`, `ip write`, `mstp device`, `ip device`) send live BACnet traffic that can modify real BAS/HVAC controllers or bus token passing. Only run active commands on authorized networks and test offline first with the built-in seeded simulators. See [SECURITY.md](./SECURITY.md) for full safety and reporting guidance.

## Documentation

- **[docs/FIELD_TECH_GUIDE.md](./docs/FIELD_TECH_GUIDE.md)** - DDC startup & troubleshooting cheat sheet
- **[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)** - Module boundaries and pure/adapter separation
- **[docs/DESIGN.md](./docs/DESIGN.md)** - Design pillars and roadmap
- **[docs/NON_ADMIN_GUIDE.md](./docs/NON_ADMIN_GUIDE.md)** - Running on locked-down PCs without local admin
- **[docs/SIEMENS_P1_P2.md](./docs/SIEMENS_P1_P2.md)** - Siemens APOGEE P1 (FLN) & P2 (BLN/ALN) tooling
- **[docs/CAPTURE_GUIDE.md](./docs/CAPTURE_GUIDE.md)** - Getting a trustworthy MS/TP capture
- **[docs/ANALYSIS_GUIDE.md](./docs/ANALYSIS_GUIDE.md)** - MS/TP metric meanings and symptom -> cause table
- **[docs/AGENT_GUIDE.md](./docs/AGENT_GUIDE.md)** - Agentic LLM development guide
- **[CONTRIBUTING.md](./CONTRIBUTING.md)** - Setup, testing, architecture rules, and PR checklist
- **[CHANGELOG.md](./CHANGELOG.md)** - Release history
- **[SECURITY.md](./SECURITY.md)** - Vulnerability reporting and field safety notice
- **[AGENTS.md](./AGENTS.md)** - Agentic guidelines and verification commands

## License

Released under the [MIT License](./LICENSE).
