# Siemens APOGEE P1 (FLN) & P2 (BLN/ALN) Support

Siemens APOGEE **P1** and **P2** are proprietary, NDA-restricted building automation protocols (there is no public ASHRAE standard or built-in Wireshark dissector). `BACnetTools` provides honest, non-admin physical- and transport-layer tooling for both protocols without guessing proprietary command dictionaries.

## 1. Siemens P1 (FLN — Field Level Network, RS-485)
- **Physical / UART**: RS-485 half-duplex, **4800 baud** default (some equipment uses 9600), **8N1**, master/subordinate polling, addresses 1–98.
- **What `BACnetTools` provides**:
  - `python -m bacnet_tools siemens p1 capture --port COMx --baud 4800 --out p1.jsonl` (works with built-in Win32 COM backend — no `pyserial` or admin required).
  - `python -m bacnet_tools siemens p1 analyze p1.jsonl`:
    - Gap-based half-duplex burst framing (`P1GapFramer`).
    - Bus utilization %, burst rate, length histogram, inter-burst gap stats (`p50`/`p95`/`max`), long-silence detection (`>= 2000 ms`), ASCII string hints, and `0x55 0xFF` detection (`possible-mstp-trunk` warning if someone wired an MS/TP trunk by mistake).

## 2. Siemens P2 (BLN / ALN — Building / Automation Level Network, Ethernet)
- **Well-known ports**:
  - `TCP/5033` (Primary P2 Transport Server), `TCP/5034` (Secondary)
  - `TCP/5400` (APOGEE Soft Controller), `TCP/5441`–`5442` (Diagnostic / IPSNIFF)
  - `UDP/8` (Multicast liveness heartbeat, e.g. `234.5.6.7:8`)
- **What `BACnetTools` provides**:
  - `python -m bacnet_tools siemens p2 scan 192.168.10.0/24` (user-mode TCP port probe, no admin required).
  - `python -m bacnet_tools siemens p2 analyze capture.pcapng`:
    - Extracts P2 TCP/UDP conversations, endpoint throughput, port breakdown, TCP RST detection (`tcp-resets`), UDP/8 heartbeat detection, and printable ASCII hints.
- **Wireshark display filter**: `tcp.port == 5033 || tcp.port == 5034 || tcp.port == 5400 || udp.port == 8`
