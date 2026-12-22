# DDC Field Technician Quick Guide

Designed for DDC startup, point checkout, and trunk troubleshooting — works on standard-user Windows laptops without admin rights.

## 1. Launch the Visual Workbench
Double-click **`BACnetTools.bat`** (or run `python -m bacnet_tools ui --open`).
- **Discover & Points**: Click **Scan BACnet/IP Network** -> click a controller -> click any point to **Override (Priority 8)** or **Release to Auto**.
- **Live Traffic & Health**: Click **Check Health** for an instant **HEALTHY / WARNING / CRITICAL** summary.
- **Capture Analyzer**: Drop any Wireshark `.pcap` / `.pcapng` to diagnose token drops, CRC errors, or broadcast storms.
- **Tools & Diagnostics**: Pick your USB-RS485 COM port, run **Auto-Detect Baud**, or check **System & Non-Admin** status.

## 2. Five-Command CLI Cheat Sheet
```powershell
$env:PYTHONPATH = "src"

python -m bacnet_tools scan                             # Find all BACnet/IP controllers
python -m bacnet_tools points 192.168.10.21             # List all points on a controller
python -m bacnet_tools get 192.168.10.21 ai 1           # Read Analog Input 1 present-value
python -m bacnet_tools set 192.168.10.21 av 1 72.5      # Override Analog Value 1 at Priority 8
python -m bacnet_tools release 192.168.10.21 av 1       # Release Priority 8 override back to Auto

python -m bacnet_tools doctor                           # Check COM ports, UDP 47808, & permissions
```

## 3. Quick Troubleshooting Table

| Symptom | Likely Cause | What to Check |
| :--- | :--- | :--- |
| **No controllers found on `scan`** | Wrong subnet, firewall, or BBMD needed | Run `doctor` to verify NIC IP; try `scan --bbmd <BBMD_IP>:47808`; to watch that subnet live, `ip serve --bbmd <BBMD_IP>:47808` |
| **UDP 47808 busy** | Another BACnet app (YABE, Niagara) is open | Close the other app or use `--port 47809` with `--bbmd` |
| **MS/TP trunk slow or dropping** | Baud mismatch, missing EOL resistor, or slow 3rd-party device | Run `mstp autobaud --port COM3` or drop capture into **Capture Analyzer** |
| **Point won't accept `set`** | Read-only object (e.g. `AI`/`BI`) or higher priority active | Toggle **Out of Service** first, or check **16-Level Priority Array** |
