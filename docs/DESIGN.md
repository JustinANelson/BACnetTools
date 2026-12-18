# BACnetTools - Design Pillars & Roadmap

**Mission:** Unified BACnet/IP (Annex J) and BACnet MS/TP (RS-485) diagnostic, capture,
analysis, client, and virtual-device tooling suite.

## Core Design Pillars
1. **Deterministic Core**: All MS/TP and BACnet/IP analysis is a pure function of `(frames/packets, config)`. No clocks, files, sockets, or unseeded randomness.
2. **Clear Boundaries**: Domain logic never imports I/O. Enforced by `ArchitectureTests`.
3. **Verifiable Increments**: Every protocol and analysis layer is backed by unit and integration tests; seeded simulators provide ground truth.
4. **Shared BACnet Core**: NPDU/APDU parsing/building, human-readable decoding, and `VirtualDevice` point/service handling are shared across both MS/TP and BACnet/IP.

## Completed Milestones
- **MS/TP Suite (migrated from WiresharkTest)**: Annex G CRCs, frame codec, stream framer, pcap/pcapng I/O, token/PFM/DER/CRC/vendor-group analysis, seeded simulator, live monitor, web UI, and active `MstpMasterNode` + `VirtualDevice`.
- **BACnet/IP Suite**: Annex J BVLC codec (`0x00`–`0x0B`), Ethernet/VLAN/Raw/SLL/Null pcap/pcapng extraction and Ethernet/IPv4/UDP pcap export, BACnet/IP analysis (duplicate instance, BVLC NAKs, broadcast storm, unanswered requests, app latency), seeded simulator (`bip-clean`, `bip-broadcast-storm`, `bip-bbmd-trouble`), UDP client (`discover`, `read`, `write`, `walk`, `bdt`, `fdt` with routed DNET/DADR support), and live UDP/virtual-LAN monitor & device.
