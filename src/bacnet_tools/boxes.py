"""Pure rules for watching and commanding many VAV boxes at once: which point is which on every box.

Domain module: no I/O, no clocks.
"""

from __future__ import annotations

import re

from .functest import CONTROLLER
from .pointlist import COMMAND_TYPES, _clean, _key, format_address

COLUMNS = {
    "damper": "Damper command", "position": "Damper position", "flow": "Airflow", "reheat": "Reheat valve",
    "perimeter": "Perimeter heating valve", "discharge": "Discharge air temp", "room": "Room temp",
}
COMMANDS = ("damper", "reheat", "perimeter")
_PERIMETER = r"\b(perim\w*|radiat\w*|radiant|baseboard|fin ?tube|ftr)\b"
_SETTING = r"\b(set ?point|set|sp|stpt|min|max|minimum|maximum|limit|factor|design)\b"
# role -> (words the name must have, words it must not have)
_GUESSES = {
    "damper": (r"\b(damper|dmpr|dpr)\b", rf"\b(pos|position|feedback|fbk|fb)\b|{_SETTING}"),
    "position": (r"\b(damper|dmpr|dpr)\b.*\b(pos|position|feedback|fbk|fb)\b", _SETTING),
    "flow": (r"\b(air ?flow|cfm|flow)\b", rf"{_SETTING}|\b(water|gpm|hw|k)\b"),
    "reheat": (r"\b(re ?heat|rht|rhv|heat|heating|htg|hw)\b", rf"{_PERIMETER}|{_SETTING}|\b(temp|temperature|mode|enable)\b"),
    "perimeter": (_PERIMETER, rf"{_SETTING}|\b(temp|temperature|enable)\b"),
    "discharge": (r"\b(discharge|supply|leaving)\b.*\b(temp|temperature)\b|\b(dat|sat|lat)\b", _SETTING),
    "room": (r"\b(zone|room|space|rm|zn)\b.*\b(temp|temperature)\b|\b(zat|rmt|znt)\b", _SETTING),
}


def general_name(point: dict) -> str:
    """A point's name with its own controller's name taken out, so it can be the same on every box."""
    return point["name"].replace(point["controller"], CONTROLLER, 1)


def _words(name: str) -> str:
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name.replace(CONTROLLER, " "))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())


def clean_columns(raw: dict) -> dict[str, str]:
    return {role: _clean(raw.get(role))[:200] for role in COLUMNS}


def guess_columns(points: list[dict]) -> dict[str, str]:
    """The most common point name that fits each column. The tech can change it."""
    counts: dict[str, dict[str, int]] = {role: {} for role in COLUMNS}
    for p in points:
        if not format_address(p):
            continue
        name = general_name(p)
        words = _words(name)
        for role, (need, avoid) in _GUESSES.items():
            if role in COMMANDS and p["obj_type"] not in COMMAND_TYPES:
                continue
            if role not in COMMANDS and p["obj_type"] not in ("AI", "AO", "AV"):
                continue
            if re.search(need, words) and not re.search(avoid, words):
                # A real input or output beats a software value with the same sort of name
                counts[role][name] = counts[role].get(name, 0) + (3 if p["obj_type"] in ("AI", "AO", "BO", "MSO") else 1)
    return {role: min(found, key=lambda n: (-found[n], n)) if found else "" for role, found in counts.items()}


def box_rows(columns: dict[str, str], points: list[dict]) -> list[dict]:
    """Every controller that has at least one of the columns, with the point for each."""
    by_controller: dict[str, dict[str, dict]] = {}
    for p in points:
        by_controller.setdefault(p["controller"], {})[_key(p["name"])] = p
    rows = []
    for name, own in by_controller.items():
        found = {}
        for role, ref in columns.items():
            p = own.get(_key(ref.replace(CONTROLLER, name))) if ref else None
            if p and format_address(p) and (role not in COMMANDS or p["obj_type"] in COMMAND_TYPES):
                found[role] = p
        if found:
            rows.append({"name": name, "points": found})
    return rows
