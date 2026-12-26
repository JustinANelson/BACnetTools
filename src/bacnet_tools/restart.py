"""Rules for restarting a controller (pure domain module).

What a controller's answer to a restart request means, what the tech has to agree to
first, and how to tell afterwards that it really restarted.
"""

from __future__ import annotations

MAX_PASSWORD = 20  # characters, the limit in the BACnet standard
UNSURE_AFTER = 60  # seconds of answering normally, with nothing to show that it restarted
SILENT_AFTER = 180  # seconds without an answer

PASSWORD_FAILURE = "class=4 code=26"
MISSING_PARAMETER = ("Reject", "reason=5")
UNKNOWN_SERVICE = ("Reject", "reason=9")


def clean_password(raw: object) -> str | None:
    """The password as typed, spaces included. Blank means none."""
    password = str(raw or "")
    if len(password) > MAX_PASSWORD:
        raise ValueError(f"a BACnet password has at most {MAX_PASSWORD} characters")
    return password or None


def warning(name: str, overrides: int) -> str:
    text = (f"{name} stops controlling its equipment until it has started again. Outputs can move, and overrides made by anyone "
            "can be lost. Make sure nobody is working on the equipment.")
    if overrides:
        text += f" BACnetTools still has {overrides} {'override' if overrides == 1 else 'overrides'} on it. Release first if you can."
    return text


def read_reply(reply: dict, password_sent: bool) -> tuple[str, str]:
    """Return `(outcome, explanation)`. The outcome is accepted, password or refused."""
    if reply.get("ok"):
        return "accepted", ""
    error = str(reply.get("error") or "no reason given")
    if error == PASSWORD_FAILURE:
        return "password", "The controller did not accept that password." if password_sent else "The controller asks for a password."
    if (reply.get("pdu"), error) == MISSING_PARAMETER and not password_sent:
        return "password", "The controller asks for a password."
    if (reply.get("pdu"), error) == UNKNOWN_SERVICE:
        return "refused", "this controller does not support restarting over BACnet"
    return "refused", f"the controller refused to restart ({error})"


def judge(seconds: float, *, online: bool, went_quiet: bool, new_start: bool | None) -> str | None:
    """How a restart turned out, or None to keep watching.

    `new_start` says whether the controller reports a different start time than before,
    and is None if it does not report one. That is better evidence than a missed answer.
    """
    if online and (new_start or (new_start is None and went_quiet)):
        return "back"
    if online and seconds >= UNSURE_AFTER:
        return "unsure"
    if not online and seconds >= SILENT_AFTER:
        return "silent"
    return None


def describe(name: str, outcome: str, seconds: float) -> str:
    return {
        "back": f"{name} restarted and is answering again after {seconds:.0f} seconds. Check that its equipment is running normally.",
        "unsure": f"{name} is answering, but nothing shows that it restarted. Check it before you try again.",
        "silent": f"{name} has not answered for {seconds:.0f} seconds since the restart. Go and check it.",
        "stopped": f"BACnetTools stopped watching {name} before it could confirm the restart.",
    }[outcome]
