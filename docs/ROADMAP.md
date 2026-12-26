# Startup and Cx Roadmap

The goal is to cover what techs get from popular OEM startup tools and commissioning software, on any brand of
BACnet controller, in one portable program.

## Working assumption
The first startup is done with the manufacturer's own tool. That tool loads the application and firmware, sets the
address and often calibrates the unit. BACnetTools takes over at the **handoff**: it brings in what the vendor tool knows,
tracks what was done, and then proves, balances, documents and closes out the work the same way on every brand.

## Where we stand

| Capability | Where it is common | BACnetTools |
| :--- | :--- | :--- |
| Points list import, revisions, retest flags | Vendor point tools, Excel | Done |
| Point-to-point (I/O) checkout with a report | Schneider Commission, Siemens ABT Go | Done |
| Commands with tracked release | Every OEM tool | Done |
| Functional tests | Cx software (written by hand), some OEM auto-tests | Done, automated on live points |
| Issues list | CxAlloy TQ, Bluerithm, Facility Grid | Done on one computer; no photos yet |
| Report and sign-off | OEM and Cx tools | Done |
| Before/after snapshots, trends | OEM tools, supervisors | Done |
| EDE import and lists built from live controllers | EDE is a common export between vendors | Done |
| Startup checklists and status for each unit | CxAlloy TQ, Facility Grid, ABT Go | Done |
| Device inventory: model, firmware, online | Every OEM tool | Done |
| VAV air balancing and balancing report | JCI, Schneider and Trane balancing tools | Done; the flow factor is changed in the vendor's tool |
| One set of tests for mixed vendors | Vendor tools only know their own names | Done; vendor names are matched to generic points |
| Automatic VAV damper and reheat valve tests | Some OEM auto-tests | Done; judged against limits the tech can change |
| Actions on many units at once, such as all dampers open | Distech XpressNetwork Utility, Trane balance mode | Done for commands |
| Photos and files on issues and checks | CxAlloy TQ, ABT Go | Phase 6 |
| Several techs on one job | All Cx software | Done through a synced folder |
| Phones and tablets | All Cx software | Phase 6 |
| Sensor offsets and setpoint schedules applied from a list | OEM tools | Phase 7 |
| Loop tuning help from a recorded response | Some OEM tools | Phase 7 |
| Schedules, alarms, controller clock checks in a job | Supervisors | Phase 7 (basic commands exist in the CLI) |
| Point checkout on MS/TP without a router | OEM service tools | Phase 7; needs hardware to test |

## Phases
- **Phase 4, vendor handoff and startup (done)**: import EDE files; read a list from live controllers; startup checklists for every
  unit, including equipment with no BACnet points; model and firmware inventory that points out odd ones.
- **Phase 5, balancing (done)**: design and measured airflow at minimum and maximum, the correction for the flow factor, a balancing
  report, and group commands that are always released. Group control also covers heating valves and temperatures for water
  balancing.
- **Phase 6, teams**: merging job files from several techs (done); photos and files, and a protected way to use the pages from a
  phone or tablet on site.
- **Phase 7, tuning and settings**: applying setpoints and offsets from a list with a preview, loop response, and time,
  schedule and alarm checks.

Everything is tested against simulated controllers. Each phase still needs a trial on real equipment before it is relied on.

## Out of scope
These stay in the manufacturer's tool: loading or editing control applications, firmware updates, licensing, and
proprietary databases. BACnetTools does not work around a vendor lock.

## Sources
The table is based on published material and general knowledge of these tools. It is not a full feature audit. Vendors change their products, so check before
quoting it.
- [JCI: balancing a single duct system](https://docs.johnsoncontrols.com/bas/r/Metasys/en-US/VAV-Balancing-Tool-and-Network-Sensors-Technical-Bulletin/6/Detailed-procedures/Balancing-a-single-duct-system) and [commissioning in CCT](https://docs.johnsoncontrols.com/bas/r/Metasys/en-US/Controller-Tool-Help/15.0/Commissioning-a-System)
- [Schneider Electric: Building Commission app](https://apps.apple.com/us/app/-/id1238629803)
- [Siemens: Desigo Engineering Framework (ABT Site and ABT Go)](https://assets.new.siemens.com/siemens/assets/api/uuid:042edf4b-5b49-4670-9b4e-cdb85829bbc1/Desigo-Engineering-Framework-presentation-EN.pdf)
- [Distech Controls: XpressNetwork Utility](https://distech-controls.com/products/detail/947823/distech-controls/xpressnetwork-utility)
- [Trane: Tracer TU](https://support.trane.com/hc/en-us/sections/18995884935053-Tracer-TU) and [VAV balance mode](https://support.trane.com/hc/en-us/articles/16077677530381-How-do-you-do-VAV-air-flow-balance-on-a-Tracker-System-VAV-Delivered-VAV)
- [CxAlloy TQ features](https://www.cxalloy.com/?p=6985), [commissioning software comparison](https://slashdot.org/software/commissioning)
- [Aranet: EDE file structure](https://help.aranet.com/base-stations/base-stations/integrations-and-3rd-party-systems/bacnet/engineering-data-exchange-file-structure)
