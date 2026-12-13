"""The apply mode, `applying.mode` in config.yaml: what the agent may send for you.

- assist (the default): the agent fills forms and saves email drafts. It never clicks a button that
  applies, submits, sends or pays, and never ticks a box. You check everything and send it yourself.
- apply_for_me: on one job you chose, "Apply for me" fills the company's form and submits it, and
  "Send email" sends the email application. It stops and asks you whenever it cannot do a step
  safely, and keeps a record of everything it sent (records.py).
- autopilot: not built yet. It works like apply_for_me (one job at a time, when you press the
  button), and the scheduled run applies to nothing.

Older configs used `applying.auto_submit`: true reads as apply_for_me, false as assist.
"""
from __future__ import annotations

import sys

ASSIST, APPLY_FOR_ME, AUTOPILOT = "assist", "apply_for_me", "autopilot"
MODES = (ASSIST, APPLY_FOR_ME, AUTOPILOT)

_said: set[str] = set()   # each note once per run


def _note(key: str, text: str) -> None:
    if key not in _said:
        _said.add(key)
        print(text, file=sys.stderr)


def configured(settings) -> str:
    """The mode as written in config.yaml (the old auto_submit key mapped to its mode)."""
    cfg = settings.section("applying", default={}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    if cfg.get("mode") is None and "auto_submit" in cfg:
        mode = APPLY_FOR_ME if cfg.get("auto_submit") is True else ASSIST
        _note("old-key", f"Note: config.yaml has `applying.auto_submit`, which is now `applying.mode`; "
                         f"read as `mode: {mode}`.")
        return mode
    mode = str(cfg.get("mode") or ASSIST).strip().lower().replace("-", "_").replace(" ", "_")
    if mode not in MODES:
        _note("bad-mode", f"Note: config.yaml has applying.mode {mode!r}, which is not assist, apply_for_me or "
                          "autopilot; working in assist mode.")
        return ASSIST
    return mode


def effective(settings) -> str:
    """The mode the agent works in now: autopilot is not built yet and works as apply_for_me."""
    mode = configured(settings)
    if mode == AUTOPILOT:
        _note("autopilot", "Note: autopilot is not built yet. It works like apply_for_me (one job at a time, "
                           "when you press Apply for me), and the scheduled run applies to nothing.")
        return APPLY_FOR_ME
    return mode


def may_send(settings) -> bool:
    """True when the agent may submit forms and send emails (after you pressed the button)."""
    return effective(settings) != ASSIST


ASSIST_REFUSAL = ("The apply mode is assist, so the agent never submits or sends; nothing was sent. "
                  "To let it, set `mode: apply_for_me` under `applying:` in config.yaml.")


def upgrade_config(settings, ask=input) -> bool:
    """Offers, in the terminal, to rewrite the old `auto_submit:` line of config.yaml as `mode:` (the
    rest of the file, comments included, stays as it is). Returns True when it changed the file."""
    import re

    import yaml

    cfg = settings.section("applying", default={}) or {}
    if not isinstance(cfg, dict) or cfg.get("mode") is not None or "auto_submit" not in cfg:
        return False
    mode = APPLY_FOR_ME if cfg.get("auto_submit") is True else ASSIST
    from .gaps import _yes
    if _yes(ask, f"Update config.yaml to the new setting (`mode: {mode}` instead of `auto_submit`) now?",
            default=True) is not True:
        return False
    path = settings.root / "config.yaml"
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(r"(?m)^([ \t]+)auto_submit:[^\n#]*?([ \t]*(?:#[^\n]*)?)$", rf"\g<1>mode: {mode}\g<2>", text,
                     count=1)
    data = yaml.safe_load(new) or {}
    if n != 1 or (data.get("applying") or {}).get("mode") != mode or "auto_submit" in (data.get("applying") or {}):
        print("Could not change config.yaml safely; under `applying:` replace `auto_submit: ...` with "
              f"`mode: {mode}` yourself.")
        return False
    path.write_text(new, encoding="utf-8")
    applying = settings.config.setdefault("applying", {})
    applying.pop("auto_submit", None)
    applying["mode"] = mode
    print(f"config.yaml now says `mode: {mode}`.")
    return True
