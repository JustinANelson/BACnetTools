# Analysis Guide - reading the report

Run: `python -m mstp_tools analyze <capture> [--baud N] [--group NAME=MACS] [--vendor-map ID=Name] [--json out.json]`

## What this can see that a remote / application-layer tool cannot
A tool that talks BACnet to devices (through IP, a router, or as a client on the trunk) only learns what devices
*choose to answer*. A passive tap on the trunk sees every frame, including the ones that never reach an application.
This toolkit measures things that exist only at the MS/TP link layer:

| Hidden problem | Where it shows in the report |
| :--- | :--- |
| Electrical/wiring damage (termination, biasing, bad drop, noisy run) | `crc-errors`, header vs data split, timeline `errors` per bucket |
| One node's transceiver corrupting traffic | `errors-cluster-on-node`, `data-crc-from-node` |
| Token loss / regeneration | `token-loss` (silences >= 500 ms), `longest_silences` with timestamps |
| Duplicate token / hidden master / split ring | `unexpected-token-source` |
| Node dropping off the bus intermittently | `token-pass-failures`, node `failed_passes_to`, `ring_changes` |
| Slow node holding up everyone | node `token_hold_ms`, `token_turnaround_ms`, `long-token-hold` |
| Trunk slow because the token rotation is slow | `token.rotation_ms` (p50/p95/max), `slow-token-rotation` |
| Devices that "answer" only by postponing | node/group `postponed_pct`, `reply-postponed-heavy` |
| Requests that die silently | `no_reply_pct` (link layer), `app_unanswered_pct` (APDU level), `unanswered-requests`, `app-timeouts` |
| Duplicate MAC addresses | `address-collision` (two different device instances announced from one MAC) |
| Broadcast storms (Who-Is, I-Am) and chatty pollers | `traffic.broadcast_services`, `services_by_node`, `wire_share_by_node_pct` |
| Poll-For-Master waste | `pfm.unanswered_bus_time_pct`, `pfm-overhead` |
| Bus congestion and protocol overhead | `utilization_pct`, `protocol_overhead_pct` |

*(I haven't verified which of these Optigo Visual BACnet can or cannot show; the point of the list is that they all
require seeing the raw frames and their timing.)*

## What this cannot see
Signal amplitude, edge quality, bias voltage, reflections, ground potential. A CRC-error pattern tells you *that* and
roughly *where* the physical layer is unhappy, not *why*. Confirm with a line-quality tester / scope.

## Metric definitions
- **Token rotation** - time between successive token frames *sent by the same node* (one lap of the ring). Every
  device's worst-case access latency is about one rotation. Samples spanning a node's absence are discarded.
- **Token turnaround** - end of the token frame addressed to a node -> start of that node's first frame. Large values
  = a slow-to-respond node (firmware load, wiring, or buffering).
- **Token hold** - token received -> that node passes the token on. Includes its data frames and any waiting.
  `max_data_frames_per_turn` is the observed Max_Info_Frames in practice.
- **Failed pass** - token sent to B, B never transmitted, and the sender moved on. `token_retries_to` counts re-sends first.
  A bad frame in between is booked as `garbled_after_token_to`, not a failure.
- **Ring changes** - a node's next-station changed (device joined, left, or was skipped).
- **PFM unanswered bus time** - bus time consumed by Poll-For-Master frames nobody answered *plus the idle wait that
  follows each one*, measured from the gaps in your capture. PFM *rate* is governed by each master's Npoll, not
  Max_Master; Max_Master bounds the sweep and the highest MAC that can ever join the ring.
- **Reply classes** (for Data-Expecting-Reply frames): immediate (reply frame directly follows), postponed
  (Reply Postponed, real answer later on the replier's own token turn), none (next frame wasn't from the target).
- **App latency** - confirmed-request end -> matching APDU response (by MAC pair + invoke ID). Captures postponed
  replies' true cost. Requests younger than 3 s at capture end are not counted as timeouts.
- **Utilisation** - wire time (10 bit-times per byte) / capture duration. Depends on `--baud`.

## Symptom -> evidence -> likely cause
| Symptom reported | Look at | Typical causes |
| :--- | :--- | :--- |
| "Controllers go offline / comm loss alarms, then recover" | `token-pass-failures`, `ring_changes`, `token-loss` | Marginal wiring at that node, termination/bias, node reboots, device overloaded |
| "Slow graphics / commands take seconds" | `token.rotation_ms` p95, group `app_latency_ms` p95 | Too many masters or data on one trunk, slow responder holding the token, high Max_Info_Frames, PFM overhead |
| "Works for a while, then everything stalls" | `longest_silences` timestamps, `unexpected-token-source` | Lost token + regeneration storm, duplicate address, chatty device flooding |
| "Only happens when device X is connected" | per-node row for X, `errors-cluster-on-node` | Faulty transceiver, wrong baud/parity on X, address clash |
| "Third-party VAVs feel sluggish" | group `postponed_pct`, `reply_latency_ms`, `app_latency_ms`, `token_hold_ms` | Slow firmware, replies postponed -> latency tied to rotation time, many polled points |
| "Random write failures / lost commands" | `no_reply_pct`, `app_unanswered_pct` | Marginal link, collisions, device busy |

## Comparing Siemens-only vs mixed-vendor networks
1. Compare **per group**, not just whole trunks. A mixed trunk's overall numbers blend fast and slow devices.
   `compare` prints one table per group.
2. Normalise for load. Rotation time scales with the number of masters and data volume. Prefer
   *per-node* metrics (turnaround, hold, reply latency, failed-pass %), which are not diluted by ring size, and use
   rotation/utilisation to describe the trunk as a whole.
3. Expect, and look for: third-party groups showing higher `postponed_pct`, higher `token_turnaround`, longer `token_hold`,
   higher `max_data_frames_per_turn` (they send more per token), and any `failed_pass_pct` / CRC attribution.
4. A difference means something only if it exceeds run-to-run variation. Capture the *same* trunk twice at different
   times and compare the pair first; that is your noise floor.
5. Note the config differences (Max_Master, Max_Info_Frames, Npoll, baud) before blaming the vendor: the
   defaults differ between product lines and dominate token behaviour.

## Thresholds
Defaults (`AnalysisConfig`): hold p95 > 100 ms, rotation p95 > 1000 ms, silence >= 500 ms (Tno_token),
CRC > 0.1% warn / 1% critical, utilisation > 50%, PFM > 5% of bus time. They are **starting heuristics**, not
standards. Calibrate against a known-healthy trunk of yours (roadmap Phase 4) and adjust.

## Validate the tool on synthetic data first
`simulate --scenario siemens-only|mixed-vendor` creates seeded traces with known faults (a postponing Trane-like node,
a flaky node with CRC damage that drops off the bus, a token loss). The integration tests assert that these are
found and correctly attributed. These are simulations - they prove the analysis logic, not your real network.
