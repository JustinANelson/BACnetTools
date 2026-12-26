"""Interactive field-tech REPL shell (`bacnet-tools shell`)."""

from __future__ import annotations

import cmd
import datetime
import json
import shlex

from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.client import discover, inspect_object, read_property, walk_device, write_property
from .device import OBJECT_TYPE_BY_NAME, PROP_PRESENT_VALUE
from .ledger import OverrideLedger, hold_minutes, release_command
from .ledger_store import PersistentOverrideLedger
from .profiles import list_profiles, load_profile
from .release_timer import ReleaseTimer, seconds_left, until_iso


def _obj_type(spec: str) -> int:
    s = spec.strip().lower()
    if s.isdigit():
        return int(s)
    if s in OBJECT_TYPE_BY_NAME:
        return OBJECT_TYPE_BY_NAME[s]
    raise ValueError(f"unknown object type: {spec}")


def _value(text: str) -> float | str:
    """Send numbers as numbers: controllers reject a setpoint written as text."""
    try:
        return float(text)
    except ValueError:
        return text


def _dadr(spec: str) -> bytes:
    if not spec:
        return b""
    s = spec.strip()
    if s.isdigit():
        return bytes([int(s)])
    return bytes.fromhex(s.replace(":", "").replace("-", ""))


class BACnetShell(cmd.Cmd):
    intro = "BACnetTools interactive shell. Type 'help' for commands, 'quit' to exit."

    def __init__(self, *, read_only: bool = False, ledger: OverrideLedger | None = None) -> None:
        super().__init__()
        self.target_ip: str = ""
        self.port: int = DEFAULT_BIP_PORT
        self.dnet: int | None = None
        self.dadr_str: str = ""
        self.read_only = read_only
        self.ledger = ledger if ledger is not None else OverrideLedger()
        self.timer = ReleaseTimer(self.ledger, self._send_release)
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
        for w in info["warnings"]:
            print(f"warning: {w}")

    def do_get(self, arg: str) -> None:
        """Read property: get <type> <instance> [prop_id]"""
        ip = self._require_target()
        parts = shlex.split(arg)
        ot, inst = _obj_type(parts[0]), int(parts[1])
        pid = int(parts[2]) if len(parts) >= 3 else PROP_PRESENT_VALUE
        res = read_property(ip, ot, inst, pid, target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        print(res.get("value") if res.get("ok") else f"error: {res.get('error')}")

    def do_set(self, arg: str) -> None:
        """Override present-value: set <type> <instance> <value> [priority] [for <minutes>]"""
        if self.read_only:
            print("error: shell is in read-only safe mode")
            return
        ip = self._require_target()
        parts, minutes = shlex.split(arg), None
        if len(parts) >= 5 and parts[-2].lower() == "for":
            minutes = hold_minutes(parts[-1])
            parts = parts[:-2]
        ot_str, inst, val = parts[0], int(parts[1]), _value(parts[2])
        prio = int(parts[3]) if len(parts) >= 4 else 8
        ot = _obj_type(ot_str)
        try:
            res = write_property(ip, ot, inst, val, priority=prio, target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        except TimeoutError as exc:
            res = {"ok": False, "error": f"{exc}; tracked as an unconfirmed override", "unconfirmed": True}
        if res.get("ok") or res.get("unconfirmed"):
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
                confirmed=bool(res.get("ok")),
                until_iso=until_iso(minutes),
            )
            if minutes is not None:
                self.timer.start()
        if res.get("ok"):
            print(f"ok (prio {prio}{f', released in {minutes:g} min or when you quit' if minutes else ''})")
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
        if res.get("ok"):
            self.ledger.release_slot(
                target=ip, port=self.port, dnet=self.dnet, dadr=self.dadr_str,
                obj_type=ot, instance=inst, priority=prio,
            )
        print("released" if res.get("ok") else f"error: {res.get('error')}")

    def do_inspect(self, arg: str) -> None:
        """Inspect object properties: inspect <type> <instance>"""
        ip = self._require_target()
        parts = shlex.split(arg)
        obj = inspect_object(ip, _obj_type(parts[0]), int(parts[1]), target_port=self.port, dnet=self.dnet, dadr=_dadr(self.dadr_str))
        print(json.dumps(obj, indent=2))

    def do_ledger(self, arg: str) -> None:
        """Show active overrides, including those saved by earlier sessions."""
        active = self.ledger.active()
        if not active:
            print("(no active overrides)")
            return
        for e in active:
            notes = f"prio {e['priority']}" if e["priority"] else "out of service"
            notes += "" if e["confirmed"] else ", unconfirmed"
            notes += f", {seconds_left(e['until_iso'])} s left" if e["until_iso"] and e["this_session"] else ""
            notes += "" if e["this_session"] else f", earlier session {e['ts_iso']}"
            print(f"  #{e['id']} {e['target']} {e['type_name']},{e['instance']} -> {e['new_value']} ({notes})")

    def do_release_all(self, arg: str) -> None:
        """Release overrides made in this session: release_all [all]  ('all' includes earlier sessions)"""
        if self.read_only:
            print("error: shell is in read-only safe mode")
            return
        entries = self.ledger.active()
        chosen = [e for e in entries if e["this_session"] or arg.strip() == "all"]
        if len(chosen) < len(entries):
            print(f"  skipping {len(entries) - len(chosen)} from earlier sessions (see 'ledger'; 'release_all all' includes them)")
        for e in chosen:
            if e["transport"] != "ip":
                print(f"  FAILED #{e['id']}: written over MS/TP; release it from the web UI")
                continue
            try:
                self._send_release(e)
            except (OSError, ValueError) as exc:  # includes timeouts: keep releasing the rest
                print(f"  FAILED #{e['id']}: {exc}")
                continue
            self.ledger.mark_released(e["id"])
            print(f"  released #{e['id']} {e['obj_type']},{e['instance']}")

    @staticmethod
    def _send_release(e: dict) -> None:
        cmd_ = release_command(e)
        res = write_property(
            e["target"],
            _obj_type(str(e["obj_type"])),
            int(e["instance"]),
            cmd_["value"],
            prop_id=int(e["prop_id"]),
            value_type=cmd_["value_type"],
            priority=cmd_["priority"],
            target_port=int(e["port"] or DEFAULT_BIP_PORT),
            dnet=e["dnet"],
            dadr=_dadr(e["dadr"]),
        )
        if not res.get("ok"):
            raise ValueError(res.get("error"))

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

    def precmd(self, line: str) -> str:
        """Accept `release-all`; cmd would otherwise parse it as `release -all`."""
        head, sep, rest = line.strip().partition(" ")
        return f"release_all{sep}{rest}" if head == "release-all" else line

    def onecmd(self, line: str) -> bool:
        """A typing mistake must not end the shell, which would release the timed overrides."""
        try:
            return super().onecmd(line)
        except IndexError:
            print("error: something is missing; type 'help' and the command name")
        except (ValueError, OSError) as exc:
            print(f"error: {exc}")
        return False

    def default(self, line: str) -> None:
        if line.strip() == "exit":
            raise SystemExit(0)
        else:
            super().default(line)


def run_shell(*, read_only: bool = False) -> int:
    shell = BACnetShell(read_only=read_only, ledger=PersistentOverrideLedger())
    try:
        shell.cmdloop()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        shell.timer.close()  # releases timed overrides, which nothing else would do later
    return 0
