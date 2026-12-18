# Capture Guide - getting an MS/TP trace you can trust

The analysis is only as good as the capture. Most "bad bus" conclusions from a bad capture are wrong.

## 1. Physical tap (listen-only)
- Use a USB-RS485 adapter wired in **parallel** on the trunk: A to A (D-/-), B to B (D+/+), plus signal
  ground/shield reference as your site practice dictates. The adapter must **never transmit**; this toolchain
  only reads, but an adapter with auto-direction will stay in receive as long as nothing writes to it.
- **Do not add termination or bias.** Turn off any on-board 120 ohm / bias jumpers on the adapter. The trunk already
  has its two end-of-line terminators; a third one (or a long stub) *creates* the faults you are looking for.
- Keep the stub short. Prefer an **isolated** adapter - a laptop's ground can differ from the trunk's, which adds noise
  (and can itself cause CRC errors that you would then wrongly blame on the bus).
- Note where you tapped (panel port, a TEC's terminals, mid-run). Reflections and noise differ by position; compare like
  with like.

## 2. Serial settings
- **8 data bits, no parity, 1 stop bit.** Baud must equal the trunk's: MS/TP commonly runs 9600 / 19200 / 38400 / 76800;
  check the field-panel / controller configuration. There is no auto-baud. A wrong baud shows as a flood of header
  CRC errors and noise bytes (`capture` prints these counts).
- Pass the same value to analysis with `--baud`; utilisation and timing maths depend on it. A wrong value shows up
  as the `timestamp-jitter` finding (frames overlapping in time).

## 3. Timestamp quality
Timestamps are taken by the PC, after the USB adapter and OS have buffered the bytes.
- FTDI-based adapters default to a **16 ms latency timer**, which batches bytes and smears every timing metric. Set it
  to 1 ms (Device Manager -> Ports -> adapter -> Properties -> Port Settings -> Advanced -> Latency Timer). Other
  chipsets have equivalent settings.
- Even at 1 ms, treat anything under a few milliseconds as indicative. Rely on **p95 / max and relative differences** between captures made
  with the *same adapter and settings*, not on single-digit-ms absolutes.
- Different capture tools stamp at different points (frame start vs end). Use `--ts-ref start|end` accordingly
  (the built-in `capture` command stamps the first byte of the frame, i.e. `start`).

## 4. Capture methods
| Method | Output | Notes |
| :--- | :--- | :--- |
| `python -m mstp_tools capture --port COM5 --baud 38400 --out f.pcap` | pcap, link type 165 | Built-in; needs `pip install pyserial`; Ctrl+C to stop. Keeps CRC-damaged frames (flagged). Validated on hardware (FTDI FT232 on COM3, 38400 baud, 5 min, 0 CRC errors). |
| `python -m mstp_tools monitor --port COM3` / `serve --port COM3 --open` | live decode / web UI | Same serial path; `--record f.pcap` also saves a Wireshark-readable pcap. Only one program can hold the port: close Wireshark/terminals first. `--replay f.pcap` needs no hardware. |
| Your existing Wireshark + dongle workflow | pcap / pcapng | Must produce link type **165 (BACNET_MS_TP)** with the `55 FF` preamble at the start of each record. Anything else is rejected with a clear message. |
| Other MS/TP sniffers (e.g. the `mstpcap` utility from the bacnet-stack project) | pcap | Verify link type 165 before relying on it. |

Wireshark's own BACnet dissector remains the best tool for **reading individual frames**; this toolkit adds the
bus-level statistics Wireshark does not compute. Useful display filters (confirm names in the filter bar's
auto-complete, they can vary by version): `mstp`, `bacnet`, `bacapp`, `mstp.frame_type == 1` (Poll For Master).

## 5. Procedure for a comparison (Siemens-only vs mixed)
1. Capture each trunk for **at least 30 minutes** (an hour is better for intermittent faults). Include a period of
   typical activity - trends, schedules, alarm/COV bursts. Say so in the notes if you didn't.
2. Keep constant: adapter, latency timer, baud, tap position type, time of day, day type.
3. Name files `site_floor_description_YYYYMMDD.pcapng` (e.g. `hq_f3_siemens-only_20261103.pcapng`). Keep `captures/`
   out of git (already ignored); captures can contain device names/IDs.
4. Record alongside each file: number of devices per vendor, their MACs, Max_Master/Max_Info_Frames settings if known,
   trunk length, and whether any router/gateway is on the trunk.
5. Analyse with groups so vendors are compared on the same trunk, not just trunk against trunk:
   ```powershell
   python -m mstp_tools analyze hq_f4_mixed.pcapng --baud 38400 --vendor-map 140=Viconics `
       --group "Siemens=1-30" --group "Viconics=31-60" --json hq_f4.json
   python -m mstp_tools compare hq_f3_siemens-only.pcapng hq_f4.json
   ```
   `--group` (explicit MAC ranges) overrides the vendor ID learned from I-Am broadcasts, which is the right call when
   a device's vendor ID is missing from the built-in table or the I-Am was never captured.

## 6. Capture pitfalls checklist
- Short capture (< a few hundred token rotations) -> percentiles are meaningless; the report shows `n` for each stat.
- Capturing only part of a trunk behind a repeater: you see only that segment.
- No I-Am in the capture -> no vendor/instance info. Start capturing, then trigger a Who-Is from a tool/workstation, or
  power-cycle one device, or just use `--group`.
- Laptop sleep / USB selective suspend can create artificial silences: the tool will report them as
  possible token loss. Disable USB selective suspend and sleep during capture.
