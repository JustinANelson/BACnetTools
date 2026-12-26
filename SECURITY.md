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
| 0.4.x   | Yes       |

## Building Automation / HVAC Field Safety Notice

BACnetTools includes **active network and device operations** in addition to passive capture and analysis tools.

> **Warning:** Commands such as `set`, `release`, `ip write`, and active virtual device/master-node modes (`mstp device`, `ip device`) transmit live BACnet traffic that can **modify real controller setpoints, overrides, priority arrays, or MS/TP token passing behavior**.

- **Authorization required:** Only run active discovery, read, write, release, or virtual device commands on networks and equipment you own or are explicitly authorized to test.
- **Operational impact:** Writing to live BAS/HVAC controllers can affect physical equipment, occupant comfort, energy systems, or life-safety interlocks. Always verify the target device instance, object type/instance, and priority level before writing.
- **Safe offline testing:** Use the built-in seeded simulators (`simulate`, `--sim-peers`) when testing, training, or validating tooling without touching live field buses.
- **Web UI:** The local server refuses cross-origin requests and requires a per-run token for changes. It has no user login, so anyone who can reach a non-loopback `--host` address can control equipment through it.
- **Controller passwords:** BACnetTools keeps a restart password in memory until it closes and never saves it. BACnet/IP normally sends it unencrypted, so a network capture taken at that moment can contain it. Do not use a password that protects anything else. With `ip reinit --password`, the shell may keep it in its history.
- **Shared jobs:** A shared job folder holds controller addresses, results and functional tests. Anyone who can write to it can change what the team's computers show and which tests they offer to run, so share it only with people who may do that.
- **Site data:** This repository is public. Never commit or attach job files, points lists, reports or captures from a real site. `scripts/check_site_data.py` refuses them; turn it on for every commit with `git config core.hooksPath .githooks`.
- **Sensitive captures:** Packet captures (`.pcap`/`.pcapng`) from real sites may contain internal IP topologies, device metadata, or site names. Review captures carefully before sharing or attaching them to bug reports.
