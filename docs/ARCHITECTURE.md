# BACnetTools - System Architecture

## High-Level Structure

```mermaid
flowchart TD
    CLI["cli.py (entry point)"] --> PCAP["pcapio.py (MS/TP + BACnet/IP pcap/pcapng)"]
    CLI --> MstpAnal["mstp/analysis.py + report.py + compare.py"]
    CLI --> BipAnal["bip/analysis.py + report.py + compare.py"]
    CLI --> Web["web.py + static/index.html"]
    CLI --> BipClient["bip/client.py (UDP client)"]
    MstpAnal --> MstpFrames["mstp/frames.py + crc.py + framer.py"]
    MstpAnal --> Bacnet["bacnet.py (shared NPDU/APDU)"]
    BipAnal --> Bvlc["bip/bvlc.py"]
    BipAnal --> Bacnet
    Decode["decode.py (MS/TP + BACnet/IP)"] --> Bacnet
    Device["device.py (shared VirtualDevice)"] --> Bacnet
    MstpLive["mstp/live.py"] --> MstpNode["mstp/mstp_node.py"]
    BipLive["bip/live.py"] --> Device
```

## Directory Layout
- `src/bacnet_tools/` - shared pure core (`bacnet`, `vendors`, `decode`, `device`, `html_report`, `snapshot`, `ledger`, `topology`, `checklist`) + unified adapters (`pcapio`, `web`, `cli`, `profiles`, `checklist_runner`, `shell`, `doctor`)
- `src/bacnet_tools/mstp/` - BACnet MS/TP protocol, analysis, simulator, and serial adapters
- `src/bacnet_tools/bip/` - BACnet/IP BVLC protocol, analysis, simulator, UDP client, and live adapters
- `src/bacnet_tools/siemens/` - Siemens APOGEE P1 (FLN) & P2 (BLN/ALN) protocol modules and adapters
- `tests/` - unit tests per layer, integration tests, and `ArchitectureTests`
- `scripts/` - verification gate (`check.py`) and portable zipapp builder (`build_zipapp.py`)

## Module Boundary Rules
1. Pure domain modules (`bacnet`, `vendors`, `decode`, `device`, `html_report`, `snapshot`, `ledger`, `topology`, `checklist`, `mstp/{crc,frames,framer,mstp_node,analysis,compare,report,monitor,sim,scenarios}`, `bip/{bvlc,analysis,compare,report,monitor,sim,scenarios}`, `siemens/{p1,p2}`) must not import `os`, `sys`, `socket`, `serial`, `time`, `datetime`, `pathlib`, `subprocess`, or any adapter/CLI module.
2. Only `mstp/sim.py` and `bip/sim.py` may import `random`, and they must use `random.Random(cfg.seed)`.
3. Cross-boundary data uses plain dataclasses (`MstpFrame`, `BipPacket`, `OverrideEntry`) or JSON-compatible dicts.
4. Rules 1-2 are enforced by `tests/test_integration.py::ArchitectureTests`.
