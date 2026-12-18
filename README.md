# BACnetTools

Full **BACnet/IP** (Annex J BVLC/UDP) and **BACnet MS/TP** (RS-485) tooling suite:
capture, analyze, compare, live web/terminal monitor, client discovery/read/write/walk,
and active virtual BACnet devices.

Pure Python (3.10+), standard library only. `pyserial` is needed only for optional live RS-485 MS/TP serial capture/device commands.

## Quickstart

```powershell
cd C:\Users\jnels\Projects\BACnetTools
$env:PYTHONPATH = "src"

# Launch the Field Workbench UI (or double-click BACnetTools.bat)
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

## Documentation
- **[docs/FIELD_TECH_GUIDE.md](./docs/FIELD_TECH_GUIDE.md)** - DDC startup & troubleshooting cheat sheet
- **[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)** - Module boundaries and pure/adapter separation
- **[docs/DESIGN.md](./docs/DESIGN.md)** - Design pillars and roadmap
- **[docs/NON_ADMIN_GUIDE.md](./docs/NON_ADMIN_GUIDE.md)** - Running on locked-down PCs without local admin
- **[docs/SIEMENS_P1_P2.md](./docs/SIEMENS_P1_P2.md)** - Siemens APOGEE P1 (FLN) & P2 (BLN/ALN) tooling
- **[docs/CAPTURE_GUIDE.md](./docs/CAPTURE_GUIDE.md)** - Getting a trustworthy MS/TP capture
- **[docs/ANALYSIS_GUIDE.md](./docs/ANALYSIS_GUIDE.md)** - MS/TP metric meanings and symptom -> cause table
- **[AGENTS.md](./AGENTS.md)** - Agentic guidelines and verification commands
