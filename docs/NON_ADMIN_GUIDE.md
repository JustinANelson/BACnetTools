# Running BACnetTools Without Local Admin Access

Corporate and field laptops often restrict local administrator privileges, block `pip install` into system directories, disable PowerShell script execution, and block Npcap/Wireshark driver installation. `BACnetTools` is designed to work cleanly in those environments.

## What Works With Zero Admin Rights

| Capability | Why it works without admin | Command / Entry |
| :--- | :--- | :--- |
| **BACnet/IP Client** (`discover`, `read`, `write`, `walk`, `rpm`, `poll`, `bdt`, `fdt`) | Standard user-mode UDP sockets (`AF_INET`, `SOCK_DGRAM`) require no raw-socket or Npcap privileges. | `python -m bacnet_tools ip discover` |
| **BACnet/IP Live UDP Monitor & Virtual Device** | User-mode UDP on `47808` (or any high port) + `127.0.0.1` Web UI. | `python -m bacnet_tools ip serve` |
| **BACnet MS/TP Live Serial & Auto-Baud** | Built-in `Win32Serial` (`ctypes` -> `kernel32.dll`) opens `\\.\COMx` directly with zero `pyserial` install. | `python -m bacnet_tools mstp ports` / `autobaud` |
| **Offline PCAP / PCAPNG Analysis & HTML Reports** | Pure-Python file parsing and self-contained HTML/SVG report generation. | `python -m bacnet_tools analyze trace.pcapng` |
| **Engineering Workbench Web UI** | Binds to `127.0.0.1` (loopback), avoiding Windows Defender Firewall UAC elevation prompts. | `BACnetTools.bat` or `python -m bacnet_tools ui --open` |
| **Single-File Portable Archive (`.pyz`)** | Stdlib `zipapp` runs directly with `python bacnet-tools.pyz` without touching `Program Files` or registry. | `python scripts/build_portable.py` |

## Common Corporate Restrictions & Workarounds

1. **No Npcap / Wireshark promiscuous capture on the laptop**:
   - You cannot capture raw Ethernet frames for *other* devices' unicast traffic without Npcap.
   - **Workaround**: Use `bacnet-tools ip monitor` (captures all BACnet/IP broadcasts and traffic addressed to your laptop), or capture on a managed switch SPAN/mirror port or BACnet router and drop the `.pcap`/`.pcapng` into the **Capture Analyzer** tab.
2. **Windows Firewall UAC prompt when binding `0.0.0.0`**:
   - Binding the Web UI to `127.0.0.1` never triggers a firewall prompt.
   - For BACnet/IP UDP, outbound client commands (`discover`, `read`, `write`, `walk`, `rpm`) usually pass without admin prompts; if binding `0.0.0.0:47808` prompts, bind your specific NIC IP (`--bind 192.168.10.50`) or use `--port 47809` with `--bbmd` Foreign Device mode.
3. **Port `47808` already in use by another BACnet tool (YABE, Niagara, etc.)**:
   - Run `python -m bacnet_tools doctor` to check port `47808`.
   - Use `--port 47809` with `ip discover --bbmd <BBMD_IP>:47808` or unicast `ip read` / `walk`.
4. **USB-to-RS485 driver installation blocked**:
   - Use adapters with Windows inbox drivers (FTDI FT232R, Silicon Labs CP210x, or USB CDC-ACM). Windows Update / inbox drivers install without admin on most policies.
5. **PowerShell `ExecutionPolicy` is `Restricted`**:
   - Launch via `BACnetTools.bat` (or `cmd.exe`) instead of `.ps1` scripts.
6. **No Python installed on the target PC**:
   - Download `BACnetTools-Portable-win64.zip` from the [latest release](https://github.com/JustinANelson/BACnetTools/releases/latest), unzip it, and double-click `BACnetTools.bat`. Python is included. For other commands, pass them to it: `BACnetTools.bat doctor`.
   - Settings and the override ledger are kept in your user folder (`.bacnet_tools`), not in the unzipped folder.
   - To build it yourself from Python's official Windows embeddable ZIP:
     `python scripts/build_portable.py --embed-python python-3.13-embed-amd64.zip`
