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
- **BACnet/IP Suite**: Annex J BVLC codec (`0x00`–`0x0B` including `Write-BDT`/`Delete-FDT-Entry`), Ethernet/VLAN/Raw/SLL/SLL2/Null pcap/pcapng extraction and Ethernet/IPv4/UDP pcap export, BACnet/IP analysis (duplicate instance, BVLC NAKs, broadcast storm, `who-is-storm`, unanswered requests, app latency), seeded simulator (`bip-clean`, `bip-broadcast-storm`, `bip-bbmd-trouble`), UDP client (`discover`, `read`, `write`, `wpm`, `walk`, `cov --listen`, `trend`, `alarms`, `ack-alarm`, `reinit`, `dcc`, `bdt`, `fdt`, `write-bdt`, `delete-fdt`, `log`, `topology` with routed DNET/DADR support), and live UDP/virtual-LAN monitor & device.
- **Field Commissioning & Workbench v0.3**: Override safety ledger with one-click Release All and CSV export, server-side `--read-only` safe mode, saved JSON site profiles, declarative commissioning checklists with HTML/CSV reports, interactive REPL (`shell`), 220+ vendor ASHRAE registry, `WritePropertyMultiple` / `ReadRange` / `COVNotification` / `Schedule` / `Calendar` / `Alarm` codecs, `max-master-waste` MS/TP diagnostic, BBMD audit + Mermaid/SVG topology maps, SSE live frame streaming, Web UI before/after capture compare, Siemens P1/P2 Web UI tools, portable `.pyz` zipapp builder, and tag-triggered PyPI/GitHub release workflow.
- **Safety & Data Integrity v0.3.1**: Override ledger tracks the real priority slot, WritePropertyMultiple, out-of-service and unanswered writes, and survives restarts; web API refuses cross-origin requests; segmented replies, walks, and COV subscriptions report missing data instead of hiding it.
- **Field Compatibility v0.4**: MS/TP extended frames (COBS, CRC-32K), batched device walks, routed virtual-device replies, SLL2 captures, renewed BBMD registration for live listening, and Python 3.11-3.14 with Windows CI.
- **Point Checkout (startup and Cx phase 1)**: job files, points lists with previewed revisions and retest flags, list-to-controller comparison, and guided checkout with tracked overrides.
- **Functional Tests (startup and Cx phase 2)**: tests by point name that run on many controllers in turn, with timed checks, questions for the tech, Stop, guaranteed release of what they command, and results kept in the job file.
- **Closeout (startup and Cx phase 3)**: issues raised and closed by results, before/after snapshots, trends, and a printable commissioning report with sign-off.
- **Vendor handoff (roadmap phase 4)**: EDE import, points lists read from live controllers, startup checklists for every unit, and a model and firmware inventory.
- **Air balancing (roadmap phase 5)**: design airflows, measured results with a flow factor suggestion, a balancing report, and timed group commands that are always released.
- **Timed overrides**: any command can release itself after a chosen time, from the pages, the shell or the command line.
- **Group control**: live table of dampers, airflow, heating valves and temperatures on every box, with several timed commands held together.
- **Generic points**: vendor point names matched to an editable, Haystack-style list, from suggestions, by hand, or from an LLM reply the tech approves.
- **Automatic VAV tests**: damper and reheat valve tests on many boxes, judged against adjustable limits and each box's own airflow setpoint, with issues, a report section and a CSV.
- **Team jobs (roadmap phase 6, first part)**: jobs shared through a Dropbox or Google Drive folder, with one owner for the points list and a choice when two people change the same setting.
- **Controller restart**: a confirmed warm start from the Controllers page, with the BACnet password asked for only when needed and never saved.

## Planned
See [ROADMAP.md](ROADMAP.md) for the next phases and how they compare with OEM and commissioning tools.

## Look of the pages

- Colors are variables at the top of `static/styles.css`, each with a light and a dark value. The reports carry their own copy, because they are saved as single files.
- Color says something about the equipment: green is good, red needs work, orange is overridden or needs care, blue is running or live data. Yellow marks what is selected. Primary buttons are ink, so they never look like a status.
- Panes share edges and corners are nearly square. Live values sit on a meter-style display that looks the same in light and dark.
- Fonts come from the computer (Bahnschrift on Windows), so nothing is downloaded on site.
