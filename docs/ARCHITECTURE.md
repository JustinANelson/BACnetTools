# BACnetTools - System Architecture

## High-Level Structure

```mermaid
flowchart TD
    CLI["cli.py (entry point)"] --> PCAP["pcapio.py (MS/TP + BACnet/IP pcap/pcapng)"]
    CLI --> MstpAnal["mstp/analysis.py + report.py + compare.py"]
    CLI --> BipAnal["bip/analysis.py + report.py + compare.py"]
    CLI --> Web["web.py + static/index.html"]
    CLI --> BipClient["bip/client.py (UDP client)"]
    MstpAnal --> MstpFrames["mstp/frames.py + crc.py + cobs.py + framer.py"]
    MstpAnal --> Bacnet["bacnet.py (shared NPDU/APDU)"]
    BipAnal --> Bvlc["bip/bvlc.py"]
    BipAnal --> Bacnet
    Decode["decode.py (MS/TP + BACnet/IP)"] --> Bacnet
    Device["device.py (shared VirtualDevice)"] --> Bacnet
    MstpLive["mstp/live.py"] --> MstpNode["mstp/mstp_node.py"]
    BipLive["bip/live.py"] --> Device
```

## Directory Layout
- `src/bacnet_tools/` - shared pure core (`bacnet`, `vendors`, `decode`, `device`, `html_report`, `snapshot`, `ledger`, `topology`, `checklist`, `pointlist`, `functest`, `issues`, `trend`, `cxreport`, `ede`, `startup`, `balance`, `boxes`, `vavtest`) + unified adapters (`pcapio`, `web`, `cli`, `profiles`, `ledger_store`, `job_store`, `job_api`, `functest_runner`, `release_timer`, `group_runner`, `vav_runner`, `recorder`, `checklist_runner`, `shell`, `doctor`)
- `src/bacnet_tools/mstp/` - BACnet MS/TP protocol, analysis, simulator, and serial adapters
- `src/bacnet_tools/bip/` - BACnet/IP BVLC protocol, analysis, simulator, UDP client, and live adapters
- `src/bacnet_tools/siemens/` - Siemens APOGEE P1 (FLN) & P2 (BLN/ALN) protocol modules and adapters
- `tests/` - unit tests per layer, integration tests, and `ArchitectureTests`
- `scripts/` - verification gate (`check.py`) and portable zipapp builder (`build_zipapp.py`)

## Module Boundary Rules
1. Pure domain modules (`bacnet`, `vendors`, `decode`, `device`, `html_report`, `snapshot`, `ledger`, `topology`, `checklist`, `pointlist`, `functest`, `issues`, `trend`, `cxreport`, `ede`, `startup`, `balance`, `boxes`, `vavtest`, `teamsync`, `restart`, `mstp/{crc,cobs,frames,framer,mstp_node,analysis,compare,report,monitor,sim,scenarios}`, `bip/{bvlc,foreign,analysis,compare,report,monitor,sim,scenarios}`, `siemens/{p1,p2}`) must not import `os`, `sys`, `socket`, `serial`, `time`, `datetime`, `pathlib`, `subprocess`, or any adapter/CLI module.
2. Only `mstp/sim.py` and `bip/sim.py` may import `random`, and they must use `random.Random(cfg.seed)`.
3. Cross-boundary data uses plain dataclasses (`MstpFrame`, `BipPacket`, `OverrideEntry`) or JSON-compatible dicts.
4. Rules 1-2 are enforced by `tests/test_integration.py::ArchitectureTests`.

## Safety Invariants
1. **Override ledger**: every write path in the web UI and shell goes through the ledger. `ledger.py` holds the rules (effective priority slot, what counts as a release, which writes of a failed WritePropertyMultiple were applied); `ledger_store.py` persists it to `~/.bacnet_tools/ledger.db`. Unanswered writes are kept as *unconfirmed*. Overrides from earlier sessions are only released by explicit id, and MS/TP entries only on the trunk they were written on.
2. **Web requests**: `web.py` checks `Host` and `Origin` on every request, and requires the per-run `X-BACnet-Token` on POST and DELETE.
3. **No silent partial data**: a response must come from the addressed device; segmented replies are returned whole or raise; walks and snapshots carry `complete` and `warnings`; a refused or lapsed COV subscription raises.

4. **Point checkout**: `job_api.py` checks that the expected device instance answers before every command or release, refuses points without a priority array, asks before replacing someone else's priority 8 override, and writes through the ledger. A point cannot pass while its override is active.
5. **Job files**: `job_store.py` keeps one SQLite file per building in `~/.bacnet_tools/jobs`. Results are only added, and removed points keep theirs. `pointlist.py` decides how a revised list matches existing points and what needs a retest; a revision applies only to the list that was previewed.
6. **Functional tests**: `functest.py` holds the step rules and decides when a result is stale; `functest_runner.py` runs one queue at a time on the server, so a test does not depend on the browser staying open. Commands and releases go through the same guarded `JobApi` methods as the checkout buttons. A run starts only if its points are free at priority 8, so everything in the ledger for them afterwards is its own to release. It releases on every way out, including Release All and `server_close`. If a release fails, the run says so, the queue ends, and the ledger entry stays.
7. **Closing out a job**: `issues.py` decides what a result does to its issue, and `job_store.py` applies that in the same transaction as the result. `recorder.py` takes snapshots and trends in the background; it only reads, and saves each controller or reading as it arrives. A missed reading is stored as blank and drawn as a gap. A snapshot and a functional test cannot run together. `cxreport.py` builds the report as one escaped, self-contained page. A sign-off stores a fingerprint of the results, tests and issues, so the report can say if the job changed afterwards. It is a record, not an electronic signature.
8. **Vendor handoff**: `ede.py` turns an EDE file into ordinary points list rows, so it goes through the same preview and revision rules as any list. A device already in the job keeps its name there. Adding a controller from the network only reads it. `startup.py` holds the checklist rules; marks are only ever added, items keep their id when reworded, and a problem raises an issue in the same transaction.
9. **Balancing and group commands**: `balance.py` judges airflows and works out the corrected flow factor; the program only reads the factor and never writes it. `boxes.py` decides which point is which on every box: it matches point names to generic points, using the tech's choices first and then suggestions from the words in the name. It also writes the text for an LLM and checks the reply; the tech carries both, so the program sends nothing, and no match from a reply is saved without approval. A job can reword the built-in generic points but not remove them, because the tests look for them. `group_runner.py` holds points on many controllers, each with its own end time, through the same guarded, tracked write as every other command. It skips points that are already overridden, and releases what it commanded on time-out, Stop, Release All or shutdown. It cannot overlap a functional test or a snapshot. The live table reads each controller in one request where it can, and reads controllers behind the same address in turn.
10. **Timed overrides**: the release time is stored with the override in the ledger. `release_timer.py` releases it when the time is up, checks first that the same controller still answers at a known address, and tries again if it fails. The last command to a priority slot decides the time. Timed overrides are also released when the program closes. Ones left by a crash are listed but not released by themselves, because the computer may be at another site. Group commands keep their own end times.
11. **VAV tests**: `vavtest.py` holds the limits and judges the readings. `vav_runner.py` tests a few boxes at once, one thread each. It closes the reheat valve before the damper moves, opens it only with air flowing, and releases the valve and damper before saving a result. The damper is also released partway through, to see whether the controller brings the airflow to its own setpoint. If a box cannot be released, no more are started. A result given by hand is saved like an automatic one, with `manual` set and a reason. It cannot overlap a functional test, a group command or a snapshot.
12. **Team jobs**: `teamsync.py` holds the merge rules and `job_sync.py` applies them. The shared folder has one gzipped JSON file per copy, written only by that copy and holding everything it knows, so any set of files can be merged in any order, more than once. A job is split into records, and each version of a record counts the changes it includes from every copy. Versions made separately are all kept: results add up, issue notes are combined, device readings take the later one, and the rest ask. Changes are found by comparing with the last sync, so other modules do not have to report them. Row numbers in a shared job contain the copy's number, and a copied or restored job file gets a new one. `job_store.py` works out retests from the list each result was recorded against. Syncing waits for running tests and group commands, and happens in one transaction after a daily backup.
13. **Restarts**: `restart.py` reads the controller's answer and decides whether it came back; `restart_runner.py` sends the request and watches. A restart is asked for once and never repeated, because a controller can restart before it answers. A changed Time_Of_Device_Restart proves a restart; without that property, going quiet and answering again counts. Restarts wait for tests, snapshots and group commands, one runs at a time, and commands to that controller are refused meanwhile. A password stays in the `Restarter` object, for the controller that accepted it. It must not reach a job file, status, error or log.

## Shared Protocol Rules
1. **Device walks**: `device.walk_objects` holds the batching and fallback rules; `bip/client.py` and `mstp/live.py` only supply the functions that send one request.
2. **MS/TP frame types**: test for a data frame with the sets in `mstp/frames.py` (`BACNET_DATA_TYPES`, `EXPECTING_REPLY`), never with types 5 and 6 alone, so extended frames are included. The node picks the extended type itself when an NPDU exceeds 501 octets.
3. **Foreign-device registration**: `bip/foreign.py` decides when to renew; the owner of the socket sends what `poll` returns.
