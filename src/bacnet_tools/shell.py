"""Interactive field-tech REPL shell (`bacnet-tools shell`)."""

from __future__ import annotations

import cmd
import datetime
import json
import shlex

from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.client import discover, inspect_object, read_property, walk_device, write_property
from .device import OBJECT_TYPE_BY_NAME, PROP_PRESENT_VALUE
from .ledger import OverrideLedger
from .profiles import list_profiles, load_profile


def _obj_type(spec: str) -> int:
    s = spec.strip().lower()
    if s.isdigit():
        return int(s)
    if s in OBJECT_TYPE_BY_NAME:
        return OBJECT_TYPE_BY_NAME[s]
    raise ValueError(f"unknown object type: {spec}")


def _dadr(spec: str) -> bytes:
    if not spec:
        return b""
    s = spec.strip()
    if s.isdigit():
        return bytes([int(s)])
    return bytes.fromhex(s.replace(":", "").replace("-", ""))


class BACnetShell(cmd.Cmd):
    intro = "BACnetTools interactive shell. Type 'help' for commands, 'quit' to exit."

    def __init__(self, *, read_only: bool = False) -> None:
        super().__init__()
        self.target_ip: str = ""
        self.port: int = DEFAULT_BIP_PORT
        self.dnet: int | None = None
        self.dadr_str: str = ""
        self.read_only = read_only
        self.ledger = OverrideLedger()
        self._update_prompt()

    def _update_prompt(self) -> None:
        tgt = self.target_ip or "no-target"
        if self.dnet is not None:
            tgt += f"@{self.dnet}:{self.dadr_str}"
        ro = " [RO]" if self.read_only else ""
        self.prompt = f"bacnet({tgt}){ro}> "

    def _require_target(self) -> str:
        if not self.target_ip:
            raise ValueError("no target set; run: use <ip> [dnet dadr]")
        return self.target_ip

    def do_use(self, arg: str) -> None:
        """Set target controller: use <ip> [dnet dadr] [port]"""
        parts = shlex.split(arg)
        if not parts:
            print(f"target={self.target_ip or '(none)'} port={self.port} dnet={self.dnet} dadr={self.dadr_str!r}")
            return
        self.target_ip = parts[0]
        self.dnet = int(parts[1]) if len(parts) >= 2 else None
        self.dadr_str = parts[2] if len(parts) >= 3 else ""
        self.port = int(parts[3]) if len(parts) >= 4 else DEFAULT_BIP_PORT
        self._update_prompt()

    def do_scan(self, arg: str) -> None:
        """Discover BACnet/IP devices: scan [timeout_s]"""
        timeout = float(arg.strip()) if arg.strip() else 2.0
        for d in discover(timeout=timeout):
            print(f"  {d['instance']:>7}  {d['ip']}:{d['port']}  {d['vendor']}")

    def do_points(self, arg: str) -> None:
        """Walk object list on current target (or given IP)."""
        ip = arg.strip() or self._require_target()
        info = walk_device(ip, target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        print(f"Device {info['instance']} ({info.get('object_name', '')}) - {len(info['objects'])} objects")
        for o in info["objects"]:
            print(f"  {o['obj_type']:<20} {o['instance']:>4}  {str(o.get('name', '')):<24} {o.get('present_value')}")

    def do_get(self, arg: str) -> None:
        """Read property: get <type> <instance> [prop_id]"""
        ip = self._require_target()
        parts = shlex.split(arg)
        ot, inst = _obj_type(parts[0]), int(parts[1])
        pid = int(parts[2]) if len(parts) >= 3 else PROP_PRESENT_VALUE
        res = read_property(ip, ot, inst, pid, target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        print(res.get("value") if res.get("ok") else f"error: {res.get('error')}")

    def do_set(self, arg: str) -> None:
        """Override present-value: set <type> <instance> <value> [priority]"""
        if self.read_only:
            print("error: shell is in read-only safe mode")
            return
        ip = self._require_target()
        parts = shlex.split(arg)
        ot_str, inst, val = parts[0], int(parts[1]), parts[2]
        prio = int(parts[3]) if len(parts) >= 4 else 8
        ot = _obj_type(ot_str)
        res = write_property(ip, ot, inst, val, priority=prio, target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        if res.get("ok"):
            self.ledger.record(
                ts_iso=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                transport="ip",
                target=ip,
                port=self.port,
                dnet=self.dnet,
                dadr=self.dadr_str,
                obj_type=ot_str,
                instance=inst,
                priority=prio,
                new_value=val,
            )
            print(f"ok (prio {prio})")
        else:
            print(f"error: {res.get('error')}")

    def do_release(self, arg: str) -> None:
        """Relinquish priority: release <type> <instance> [priority]"""
        if self.read_only:
            print("error: shell is in read-only safe mode")
            return
        ip = self._require_target()
        parts = shlex.split(arg)
        ot, inst = _obj_type(parts[0]), int(parts[1])
        prio = int(parts[2]) if len(parts) >= 3 else 8
        res = write_property(ip, ot, inst, 0, value_type="null", priority=prio, target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        print("released" if res.get("ok") else f"error: {res.get('error')}")

    def do_inspect(self, arg: str) -> None:
        """Inspect object properties: inspect <type> <instance>"""
        ip = self._require_target()
        parts = shlex.split(arg)
        obj = inspect_object(ip, _obj_type(parts[0]), int(parts[1]), target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        print(json.dumps(obj, indent=2))

    def do_ledger(self, arg: str) -> None:
        """Show active overrides recorded in this shell session."""
        active = self.ledger.active()
        if not active:
            print("(no active overrides)")
            return
        for e in active:
            print(f"  #{e['id']} {e['target']} {e['obj_type']},{e['instance']} -> {e['new_value']} (prio {e['priority']})")

    def do_release_all(self, arg: str) -> None:
        """Release all active overrides in this shell session."""
        if self.read_only:
            print("error: shell is in read-only safe mode")
            return
        for e in self.ledger.active():
            res = write_property(
                e["target"],
                _obj_type(str(e["obj_type"])),
                int(e["instance"]),
                0,
                value_type="null",
                priority=int(e["priority"] or 8),
                target_port=int(e["port"] or DEFAULT_BIP_PORT),
                dnet=e["dnet"],
                dadr=_dadr(e["dadr"]),
            )
            if res.get("ok"):
                self.ledger.mark_released(e["id"])
                print(f"  released #{e['id']} {e['obj_type']},{e['instance']}")
            else:
                print(f"  FAILED #{e['id']}: {res.get('error')}")

    def do_profile(self, arg: str) -> None:
        """List or load saved site profile: profile [name]"""
        name = arg.strip()
        if not name:
            for p in list_profiles():
                print(f"  {p['name']} ({p['path']})")
            return
        data = load_profile(name)
        print(json.dumps(data, indent=2))
        if data.get("target_ip"):
            self.target_ip = str(data["target_ip"])
            self.port = int(data.get("port") or DEFAULT_BIP_PORT)
            self._update_prompt()

    def do_quit(self, arg: str) -> bool:
        """Exit the shell."""
        return True

    def do_EOF(self, arg: str) -> bool:  # noqa: N802
        print()
        return True

    def default(self, line: str) -> None:
        if line.strip() == "release-all":
            self.do_release_all("")
        elif line.strip() == "exit":
            raise SystemExit(0)
        else:
            super().default(line)


def run_shell(*, read_only: bool = False) -> int:
    try:
        BACnetShell(read_only=read_only).cmdloop()
    except (KeyboardInterrupt, SystemExit):
        pass
    return 0
