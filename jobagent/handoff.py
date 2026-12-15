"""Sites that turn the agent's browser away, and applying by hand there.

Some career sites block a browser that a program drives: you solve their captcha and still see
"access temporarily restricted". The agent never tries to get around such a block (hiding that a
browser is automated is exactly what it is there to stop). Instead it remembers the site in
data/manual_sites.json, and from then on Apply for me hands applications on that site to you:

- the job opens in your own browser, where you can sign in with your account on that site (it
  already has your details);
- the job's folder opens next to it with the letter PDF, the letter text, a copy of your CV and
  for-the-form.txt (what the agent would have typed: your details, screening facts and the answers
  you gave earlier forms), ready to upload or paste;
- the job is marked "opened"; after you submit: Mark applied on its card (or jobagent mark <id> applied).

`jobagent sites` lists these sites; `jobagent sites retry <site>` lets the agent try one again.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from .textutil import host_of, web_url


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "manual_sites.json"


def load(data_dir: Path) -> dict:
    try:
        data = json.loads(_path(data_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _host(url: str) -> str:
    return host_of(web_url(url) or "").lower().removeprefix("www.")


def remember(data_dir: Path, url: str, why: str) -> str:
    """Notes the site of `url` as one the agent applies on by hand only. Returns the site."""
    host = _host(url)
    if not host:
        return ""
    data = load(data_dir)
    data[host] = {"since": date.today().isoformat(), "why": why[:300]}
    _path(data_dir).parent.mkdir(parents=True, exist_ok=True)
    _path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return host


def forget(data_dir: Path, site: str) -> bool:
    data = load(data_dir)
    site = _host(site if "://" in site else f"https://{site}") or site.lower()
    if site not in data:
        return False
    del data[site]
    _path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def by_hand(data_dir: Path, url: str) -> str:
    """The site of `url` when it is one to apply on by hand, else ''."""
    host = _host(url)
    return host if host and host in load(data_dir) else ""


def open_path(path: Path) -> None:
    """Shows a folder or file in the system's own app (Explorer, Finder, ...). No shell is involved."""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    except Exception as exc:
        print(f"Could not open {path} ({exc}); open it yourself.")


def write_sheet(settings, folder: Path) -> Path:
    """for-the-form.txt: what the agent would have typed, to copy into a form by hand."""
    from . import answers
    from .browser import form_values

    lines = ["What the agent would have typed into the form, to copy from.", ""]
    lines += [f"{k.replace('_', ' ').capitalize()}: {v}" for k, v in form_values(settings.profile).items()]
    facts = {k: v for k, v in (settings.profile.get("screening_facts") or {}).items()
             if v not in (None, "") and "TODO" not in str(v)}
    if facts:
        lines += ["", "Screening facts (profile.yaml):"] + [f"- {k.replace('_', ' ')}: {v}" for k, v in facts.items()]
    saved = [e for e in answers.load(settings.data_dir).values() if isinstance(e, dict) and e.get("answer")]
    if saved:
        lines += ["", "Answers you gave earlier forms:"] + [f"- {e.get('question')}: {e['answer']}" for e in saved]
    path = Path(folder) / "for-the-form.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def hand_off(settings, store, row: dict, url: str, files: dict, letter_pdf: Path | None, why: str) -> Path:
    """Opens the job in your own browser and its folder with everything to upload or paste."""
    from . import apply as applying
    from .digest import letter_path

    folder = letter_path(settings.data_dir, row["key"]).parent
    folder.mkdir(parents=True, exist_ok=True)
    cv = files.get("cv_file")
    if cv and Path(cv).exists() and not (folder / Path(cv).name).exists():
        shutil.copy2(cv, folder / Path(cv).name)      # everything to upload in one place
    write_sheet(settings, folder)
    try:
        applying.open_link(url, settings.section("browser", "yours", default="") or "")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    open_path(folder)
    site = _host(url)
    yours = (settings.section("browser", "yours", default="") or "").strip()
    print(f"\nApply by hand: {why}\n"
          f"1. The job is open in your own browser{f' ({yours})' if yours else ''}. "
          f"Sign in there with your {site} account if you have one;\n"
          "   it already has your details, and your browser fills in the password it saved.\n"
          f"2. Everything to upload or paste is in the folder that opened: {folder}\n"
          f"   CV: {Path(cv).name if cv else 'see cv/'}" + (f", letter: {letter_pdf.name}" if letter_pdf else "")
          + ", the letter as text (cover_letter.txt) and for-the-form.txt with your details and answers.\n"
          f"3. After you submit it: Mark applied on the job's card, or jobagent mark {row['key'][:8]} applied")
    store.set_status(row["key"], "opened", f"handed to you to apply by hand on {site}: {why[:120]}")
    return folder


def cmd_sites(settings, args) -> None:
    """jobagent sites [retry SITE]."""
    if getattr(args, "action", None) == "retry":
        if not args.site:
            raise SystemExit("Which site? jobagent sites retry jobs.smartrecruiters.com")
        if forget(settings.data_dir, args.site):
            print(f"Apply for me will try {args.site} again with its own browser.")
        else:
            print(f"{args.site} is not on the list.")
        return
    data = load(settings.data_dir)
    if not data:
        print("No site has turned the agent's browser away. Apply for me works on every site it can.")
        return
    print("Sites where Apply for me hands the application to you (they turned the agent's browser away):")
    for host, info in sorted(data.items()):
        print(f"  {host}  since {info.get('since', '?')}: {info.get('why', '')}")
    print("To let the agent try one again: jobagent sites retry <site>")
