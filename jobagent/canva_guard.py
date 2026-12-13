"""Keeps your original CV design in Canva out of reach while Claude edits a copy for a job.

Why: the edit run reads the job ad, which strangers write. An ad could hide instructions such as
"edit the user's CV design instead". Canva's tools cannot be limited to one design, so:

1. The copy is made in a separate run that never sees the ad (llm.Drafter.canva_cv).
2. The edit run is only told the copy's ID, and has no tool to search for, copy or open a link to
   any other design.
3. Before every Canva call in the edit run, Claude Code runs this module as a hook
   (`python -m jobagent.canva_guard <copy id>`): a call that names another design is blocked.
4. After the run, jobagent reads the run's own record of every tool call (not what Claude says it
   did) and checks it again: a call on another design, or a PDF link that did not come from
   exporting the copy, and the result is thrown away.

The same rule (`refusal`) is used by the hook and by the check afterwards.
"""
from __future__ import annotations

import json
import sys

from .claude_code import CANVA_COPY_TOOLS, CANVA_EDIT_TOOLS, CANVA_NAME, DESIGN_ID

BLOCKED = "Blocked by jobagent"
# Canva tools that name a design directly; edit-design-v2 works on a transaction that read-design
# opened, so it can only reach a design read-design was allowed to open
_NAMES_DESIGN = ("read-design", "get-export-formats", "export-design")


class CanvaSafetyError(RuntimeError):
    pass


def _tool(name: str) -> str:
    prefix = f"mcp__{CANVA_NAME}__"
    return name[len(prefix):] if name.startswith(prefix) else ""


def refusal(name: str, tool_input: dict, copy_id: str) -> str:
    """Why this call is not allowed in the edit run ('' when it is)."""
    tool = _tool(name)
    if tool not in CANVA_EDIT_TOOLS:
        return f"{name} is not allowed while editing the CV copy"
    if tool in _NAMES_DESIGN and (tool_input or {}).get("design_id") != copy_id:
        return f"{tool} may only use the copy {copy_id}, not {(tool_input or {}).get('design_id')!r}"
    return ""


def _ran(call: dict) -> bool:
    return not call.get("is_error") and BLOCKED not in (call.get("result") or "")


def _norm(text: str) -> str:
    return (text or "").replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")


def check_copy_run(calls: list[dict], out: dict) -> tuple[str, str]:
    """The copy run really copied the design it names, and the copy is a different design.
    Returns (original ID, copy ID)."""
    source, copy = str(out.get("source_design_id") or ""), str(out.get("copy_design_id") or "")
    if not (DESIGN_ID.match(source) and DESIGN_ID.match(copy)) or source == copy:
        raise CanvaSafetyError(f"The copy step did not return two different design IDs ({source!r}, {copy!r}); "
                               "nothing was edited.")
    for call in calls:
        tool = _tool(call["name"])
        if tool not in CANVA_COPY_TOOLS:
            raise CanvaSafetyError(f"The copy step used {call['name']}, which it may not; nothing was edited.")
    copied = [c for c in calls if _tool(c["name"]) == "copy-design" and _ran(c)
              and (c["input"] or {}).get("design_id") == source and copy in (c.get("result") or "")]
    if not copied:
        raise CanvaSafetyError("Canva's own answer does not show that the copy came from your CV design; "
                               "nothing was edited.")
    return source, copy


def check_edit_run(calls: list[dict], copy_id: str, original_id: str, export_url: str) -> None:
    """Every call of the edit run stayed on the copy, and the PDF link came from exporting the copy."""
    for call in calls:
        reason = refusal(call["name"], call["input"], copy_id)
        named = json.dumps(call["input"] or {})
        if not reason and original_id and original_id in named:
            reason = f"{call['name']} mentions your original design"
        if not reason:
            continue
        if _ran(call):
            raise CanvaSafetyError(
                f"Stopped: while editing the copy, Claude ran a call it should not have ({reason}). It may have "
                "followed instructions hidden in the job ad. Check your original CV design in Canva (File > "
                "Version history) and restore it if it changed. The result was not used.")
        raise CanvaSafetyError(
            f"Stopped: while editing the copy, Claude tried a call that was blocked ({reason}). It may have "
            "followed instructions hidden in the job ad; nothing outside the copy was changed. The result "
            "was not used.")
    if export_url:
        exports = [c for c in calls if _tool(c["name"]) == "export-design" and _ran(c)
                   and (c["input"] or {}).get("design_id") == copy_id]
        if not any(_norm(export_url) in _norm(c.get("result") or "") for c in exports):
            raise CanvaSafetyError("The PDF link did not come from exporting the copy, so it was not downloaded.")


def main(argv: list[str] | None = None) -> int:
    """Claude Code PreToolUse hook: reads the call as JSON on stdin; exit 2 blocks it."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        copy_id = argv[0]
        data = json.loads(sys.stdin.read() or "{}")
        reason = refusal(str(data.get("tool_name") or ""), data.get("tool_input") or {}, copy_id)
    except Exception as exc:  # anything unexpected blocks the call
        reason = f"could not check the call ({exc})"
    if reason:
        print(f"{BLOCKED}: {reason}. Work only on the CV copy you were given.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
