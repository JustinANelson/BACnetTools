# Security & Field Safety Policy

## Reporting a Vulnerability

If you discover a security vulnerability in BACnetTools, **please do not open a public issue**.

Instead, report it privately using **GitHub Security Advisories**:
1. Go to the [Security Advisories](https://github.com/JustinANelson/BACnetTools/security/advisories) page for this repository.
2. Click **"Report a vulnerability"** and include:
   - A description of the issue and its potential impact.
   - Steps to reproduce or a minimal proof of concept.
   - Affected version / commit hash.

We aim to acknowledge reports promptly and coordinate a fix before public disclosure.

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 0.2.x   | Yes       |

## Building Automation / HVAC Field Safety Notice

BACnetTools includes **active network and device operations** in addition to passive capture and analysis tools.

> **Warning:** Commands such as `set`, `release`, `ip write`, and active virtual device/master-node modes (`mstp device`, `ip device`) transmit live BACnet traffic that can **modify real controller setpoints, overrides, priority arrays, or MS/TP token passing behavior**.

- **Authorization required:** Only run active discovery, read, write, release, or virtual device commands on networks and equipment you own or are explicitly authorized to test.
- **Operational impact:** Writing to live BAS/HVAC controllers can affect physical equipment, occupant comfort, energy systems, or life-safety interlocks. Always verify the target device instance, object type/instance, and priority level before writing.
- **Safe offline testing:** Use the built-in seeded simulators (`simulate`, `--sim-peers`) when testing, training, or validating tooling without touching live field buses.
- **Web UI:** The local server refuses cross-origin requests and requires a per-run token for changes. It has no user login, so anyone who can reach a non-loopback `--host` address can control equipment through it.
- **Sensitive captures:** Packet captures (`.pcap`/`.pcapng`) from real sites may contain internal IP topologies, device metadata, or site names. Review captures carefully before sharing or attaching them to bug reports.
