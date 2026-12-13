"""Daily digest: an HTML page with your top jobs, scores, reasons and drafts."""
from __future__ import annotations

from datetime import date
from html import escape
from pathlib import Path

from . import records
from .db import Store
from .referral import is_referral_flag
from .textutil import host_of, web_url

CSS = """
body{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#1d1d1f;background:#fafafa}
h1{font-size:1.6rem}.card{background:#fff;border:1px solid #e3e3e3;border-radius:10px;padding:1.2rem 1.4rem;margin:1.2rem 0}
.top{display:flex;justify-content:space-between;gap:1rem;align-items:baseline}.score{font-size:1.8rem;font-weight:700}
.meta{color:#666}.flag{display:inline-block;background:#fff4d6;border:1px solid #f0d58a;border-radius:6px;padding:0 .4rem;margin:.15rem .2rem 0 0;font-size:.85rem}.flag.ref{background:#e3f6e8;border-color:#8fd19e;font-weight:600}
table{border-collapse:collapse;margin:.6rem 0;font-size:.9rem}td{padding:.15rem .6rem;border-bottom:1px solid #eee}td.p{text-align:right;font-weight:600}
pre{white-space:pre-wrap;background:#f6f6f6;padding:.8rem;border-radius:8px;font:inherit}code{background:#eee;padding:0 .3rem;border-radius:4px}
details{margin:.5rem 0}summary{cursor:pointer;font-weight:600}
.actions{display:flex;flex-wrap:wrap;gap:.4rem;margin-top:.8rem}
.actions button,.bar button,.actions select{font:inherit;font-size:.9rem;padding:.35rem .8rem;border-radius:7px;border:1px solid #c9c9c9;background:#fff;cursor:pointer}
.actions button:hover,.bar button:hover{background:#f0f0f0}.actions button.main{background:#1d1d1f;color:#fff;border-color:#1d1d1f}
.actions button.main:hover{background:#333}.actions button:disabled{opacity:.45;cursor:default}
.status{display:inline-block;font-size:.8rem;padding:0 .5rem;border-radius:6px;background:#e8f0fe;color:#1a4fb8;margin-left:.4rem}
.bar{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;padding:.3rem 0}.sticky{position:sticky;top:0;background:#fafafa;z-index:2;padding:.3rem 0;border-bottom:1px solid #eee}
#log{position:fixed;right:1rem;bottom:1rem;max-width:480px;max-height:45vh;overflow:auto;background:#1d1d1f;color:#f5f5f5;
border-radius:10px;padding:.8rem 1rem;font:13px/1.45 ui-monospace,Consolas,monospace;white-space:pre-wrap;display:none;box-shadow:0 6px 24px #0003}
#log .x{float:right;cursor:pointer;color:#aaa}
.filters{display:flex;gap:.8rem;align-items:center;flex-wrap:wrap;font-size:.9rem;margin:.4rem 0}
.filters input[type=search]{font:inherit;padding:.3rem .6rem;border:1px solid #c9c9c9;border-radius:7px;min-width:16rem}
.filters select{font:inherit;padding:.25rem .4rem;border-radius:7px;border:1px solid #c9c9c9}
#progress{display:none;background:#e8f0fe;border:1px solid #b6cbf5;border-radius:8px;padding:.5rem .8rem;margin:.4rem 0}
.record{background:#f3f7ff;border-radius:8px;padding:.3rem .7rem}.record table{font-size:.85rem}
.dstate{font-size:.85rem;color:#1a4fb8;margin-left:.3rem}.how{margin:.6rem 0 0;font-size:.9rem}.ready{display:inline-block;font-size:.8rem;padding:0 .5rem;border-radius:6px;background:#e3f6e8;color:#1e7a35;margin-left:.4rem;font-weight:600}.card.fresh{box-shadow:0 0 0 3px #8fd19e}
"""

SCRIPT = Path(__file__).resolve().parent / "static" / "digest.js"


def script_text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def letter_path(data_dir: Path, key: str) -> Path:
    return data_dir / "applications" / key / "cover_letter.txt"


def write_letter_files(data_dir: Path, row: dict) -> Path | None:
    """Save the draft letter as an editable text file (your edits win when applying)."""
    draft = row.get("draft") or {}
    if not draft.get("cover_letter"):
        return None
    path = letter_path(data_dir, row["key"])
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(draft["cover_letter"], encoding="utf-8")
        answers = "\n\n".join(f"Q: {a['question']}\nA: {a['answer']}" for a in draft.get("screening_answers", []))
        (path.parent / "screening_answers.txt").write_text(answers, encoding="utf-8")
    return path


def _apply_buttons(row: dict, auto: bool = False) -> tuple[list[tuple[str, str, str]], str]:
    """(label, action, tooltip) for each way to apply to this job, best first, and a one-line hint.
    With auto (the apply_for_me mode, modes.py), "Apply for me" / "Send email" come first."""
    from .apply import apply_target

    _, kind = apply_target(row)
    board = host_of(web_url(row.get("url") or "")).removeprefix("www.") or "the job board"
    out = []
    if auto and row.get("apply_email"):
        out.append(("Send email", "send",
                    f"Sends your application to {row['apply_email']} with your CV and letter now, "
                    "keeps a copy in Sent and marks it applied."))
    if auto and kind != "search":
        out.append(("Apply for me", "submit",
                    "The agent fills the company's form and sends it. At a captcha, or a required field it cannot "
                    "fill, it waits for you to do it in its window; screenshots are kept."))
    if auto and kind == "search":
        out.append(("Find on company site and apply for me", "submit",
                    f"Opens a web search for this job on the company's own site (never {board}). Open the "
                    "company's form, press Enter in the terminal, and the agent fills and sends it."))
    if row.get("apply_email"):
        out.append(("Save email draft", "apply",
                    f"Puts an email to {row['apply_email']} with your CV and letter in your Drafts folder. You send it."))
    if kind == "search":
        out.append(("Find on company site and fill", "assist",
                    f"Opens the agent's browser with a web search for this job on the company's own site "
                    f"(never {board}). Click the company's ad and its Apply button; then it fills the form. You submit."))
        hint = (f"Found on {escape(board)}: <b>Find on company site and fill</b> fills the form on the company's own site; "
                f"<b>Open ad</b> opens it on {escape(board)}, where you apply yourself.")
    else:
        out.append(("Open and fill form", "assist",
                    "Opens the agent's browser on the company's application page, signs in or creates the account, "
                    "fills every field it can and uploads your files. You check it and click submit."))
        hint = "<b>Open and fill form</b>: the agent fills the company's form, you click submit."
    if row.get("apply_email"):
        hint = "<b>Save email draft</b> is the easiest: the ad gives an email address. Or: " + hint[0].lower() + hint[1:]
    if auto:
        hint = ("<b>" + escape(out[0][0]) + "</b> sends the application for you (it waits for you at a captcha or a field it cannot "
                "fill). " + hint)
    out.append(("Open ad", "open", "Opens the job ad in your normal browser; nothing is filled"))
    return out, hint


# Applied already (or submitted without a confirmation): the card shows what was sent, not apply buttons
DONE = ("not_confirmed", "applied", "interview", "offer", "rejected", "withdrawn")


def _mark_select(key: str) -> str:
    return (f'<select data-mark="{key}" aria-label="Mark as">'
            '<option value="">Mark as...</option><option>interview</option><option>offer</option>'
            '<option>rejected</option><option>withdrawn</option></select>')


def _buttons(row: dict, auto: bool = False) -> str:
    key = row["key"][:8]

    def b(label: str, action: str, cls: str = "", title: str = "") -> str:
        return (f'<button class="{cls}" title="{escape(title)}" data-action="{action}" data-id="{key}">'
                f"{escape(label)}</button>")

    if row["status"] in DONE:
        out = [b("Mark applied", "applied", "main", "You checked it went through; sets a follow-up reminder")
               ] if row["status"] == "not_confirmed" else []
        return f'<div class="actions">{"".join(out)}{_mark_select(key)}</div>'

    applies, hint = _apply_buttons(row, auto)
    has_letter = bool(row.get("draft"))
    out = [b(label, action, "main" if i == 0 and has_letter else "", title)
           for i, (label, action, title) in enumerate(applies)]
    if has_letter:
        out += [b("Edit letter", "edit", title="Opens the letter text file; your edits are used"),
                b("Letter PDF", "letter", title="Renders the letter in your template and opens it")]
    else:
        out.insert(0, b("Generate motivation letter", "draft", "main",
                        title="Claude writes the motivation letter in your template, picks your best projects and "
                              "answers the usual screening questions (about a minute, in the background)"))
    out += [b("Tailor CV", "tailor", title="Claude (and Canva) make a CV copy for this job, in a terminal window"),
            b("Mark applied", "applied", title="After you submitted it; sets a follow-up reminder"),
            b("Skip", "skip", title="Not interested")]
    out.append(_mark_select(key))
    return f'<p class="meta how">How to apply: {hint}</p><div class="actions">{"".join(out)}</div>'


def _card(row: dict, data_dir: Path, interactive: bool = False, auto: bool = False) -> str:
    key = row["key"][:8]
    draft = row.get("draft") or {}
    all_flags = row.get("flags") or []
    flags = "".join(f'<span class="flag ref">{escape(f)}</span>' for f in all_flags if is_referral_flag(f)) + "".join(
        f'<span class="flag">{escape(f)}</span>' for f in all_flags if not is_referral_flag(f))
    rows = "".join(
        f"<tr><td>{escape(b['factor'])}</td><td class='p'>{b['points']:+d}</td><td>{escape(b['detail'])}</td></tr>"
        for b in row.get("score_breakdown") or []
    )
    links = [web_url(u) for u in (row["url"], *(row.get("extra_urls") or []))]  # http(s) only
    link_html = " · ".join(f'<a href="{escape(u)}" rel="noreferrer noopener" target="_blank">'
                           f'{escape(host_of(u))}</a>' for u in links if u)
    search = " ".join(x for x in (row["title"], row.get("company") or "", row.get("location") or "")).lower()
    attrs = (f' data-score="{row.get("score") or 0}" data-letter="{1 if draft else 0}"'
             f' data-ref="{1 if any(is_referral_flag(f) for f in all_flags) else 0}" data-q="{escape(search)}"')
    dstate = ('<span class="ready">Letter ready</span>' if draft else
              f'<span class="dstate" id="d-{key}"></span>' if interactive else "")
    parts = [
        f'<div class="card" id="{key}"{attrs}><div class="top"><div><h2 style="margin:0">{escape(row["title"])}</h2>',
        f'<div class="meta">{escape(row.get("company") or "")} · {escape(row.get("location") or "")} · via {escape(row["source"])}'
        f'<span class="status" id="s-{key}">{escape(row["status"])}</span>{dstate}</div></div>',
        f'<div class="score">{row.get("score") or 0}</div></div>',
        f"<div>{flags}</div>",
        f"<p>{escape(row.get('explanation') or '')}</p>" if row.get("explanation") else "",
        f"<details><summary>Score breakdown</summary><table>{rows}</table></details>",
    ]
    if draft:
        letter = letter_path(data_dir, row["key"])
        parts.append(
            f"<details><summary>Cover letter draft ({escape(draft.get('subject', ''))})</summary>"
            f"<pre>{escape(letter.read_text(encoding='utf-8') if letter.exists() else draft.get('cover_letter', ''))}</pre></details>"
        )
        if draft.get("selected_projects"):
            parts.append(f"<p><b>Projects to highlight:</b> {escape(', '.join(draft['selected_projects']))}</p>")
        qa = "".join(
            f"<p><b>{escape(a['question'])}</b><br>{escape(a['answer'])}</p>" for a in draft.get("screening_answers", [])
        )
        parts.append(f"<details><summary>Screening answers</summary>{qa}</details>")
        if draft.get("missing_info"):
            parts.append(f"<p><b>Fill in before sending:</b> {escape('; '.join(draft['missing_info']))}</p>")
    parts += [records.html(rec) for rec in records.load(data_dir, row["key"])]   # what the agent sent
    if interactive:
        parts.append(f"<p>{link_html}</p>{_buttons(row, auto)}</div>")
        return "".join(parts)
    if row["status"] in DONE:
        parts.append(f"<p>{link_html}</p><p class='meta'>Details: <code>jobagent show {key}</code></p></div>")
        return "".join(parts)
    applies, _ = _apply_buttons(row)
    cmds = {"apply": "jobagent apply {k}", "assist": "jobagent apply {k} --assist", "open": "jobagent apply {k} --open"}
    hint = " · ".join(f"{escape(label)}: <code>{cmds[action].format(k=key)}</code>" for label, action, _ in applies)
    parts.append(f"<p>{link_html}</p><p class='meta'>{hint} (add <code>--approve</code> if you have not "
                 f"approved it) · Skip: <code>jobagent skip {key}</code></p></div>")
    return "".join(parts)


def render_card(store: Store, data_dir: Path, key: str, auto: bool = False) -> str:
    """One interactive card, e.g. to show a letter that was just written without reloading the page."""
    row = store.get(key)
    if not row:
        return ""
    write_letter_files(data_dir, row)
    return _card(row, data_dir, interactive=True, auto=auto)


def render_digest(store: Store, data_dir: Path, size: int | None = None, token: str | None = None,
                  auto: bool = False) -> str:
    """The digest page: every job that passed the filters, best first (or the best `size`).
    With a token it has working buttons (served by `jobagent serve`)."""
    interactive = token is not None
    rows = store.by_status("drafted", "scored")
    if size:
        rows = rows[:size]
    busy = store.by_status("approved", "opened", "draft_saved", "not_confirmed") if interactive else []
    # Sent by the agent: the newest 20 applied jobs that have a record
    sent = [r for r in store.by_status("applied") if records.load(data_dir, r["key"])]
    sent = sorted(sent, key=lambda r: r.get("applied_at") or "", reverse=True)[:20]
    for row in rows + busy:
        write_letter_files(data_dir, row)
    follow = store.due_follow_ups()
    today = date.today().isoformat()
    body = [f"<h1>Job digest · {today}</h1>"]
    with_letter = sum(1 for r in rows if r.get("draft"))
    body.append(f"<p class='meta'>{len(rows)} jobs passed your filters, best first; {with_letter} have a letter. "
                + ("Nothing is sent until you press <b>Apply for me</b> or <b>Send email</b> on a job."
                   if auto and interactive else "Nothing is sent until you approve and click send yourself.")
                + (" Press <b>Generate motivation letter</b> on any job to get one." if interactive else
                   " For clickable buttons run <code>jobagent serve</code>.") + "</p>")
    body.append("<div class='sticky'>")
    if interactive:
        body.append("<div class='bar'><button data-action='reload'>Refresh</button>"
                    "<button data-action='run'>Search for new jobs</button>"
                    "<button data-action='status'>Status</button>"
                    "<span class='meta'>Keep the terminal that opened this page running while you use it. "
                    "</span></div>")
    body.append("<div class='filters'><input type='search' id='q' placeholder='Search title, company, city'>"
                "<label>Min score <select id='min'><option value='0'>any</option><option>40</option>"
                "<option>50</option><option>60</option><option>70</option></select></label>"
                "<label><input type='checkbox' id='fl'> with letter</label>"
                "<label><input type='checkbox' id='fr'> referral companies</label>"
                "<span class='meta' id='count'></span></div>")
    if interactive:
        body.append("<div id='progress'></div>")
    body.append("</div>")
    if follow:
        def fu(r: dict) -> str:
            k = r["key"][:8]
            act = (f"<button data-action='followup' data-id='{k}'>Prepare follow-up</button>" if interactive
                   else f"<code>jobagent followup {k}</code>")
            return f"<li>{escape(r['title'])} at {escape(r.get('company') or '')} (applied {r['applied_at'][:10]}) {act}</li>"
        body.append(f"<div class='card'><b>Follow-ups due</b><ul>{''.join(fu(r) for r in follow)}</ul></div>")
    if busy:
        body.append("<h2>In progress</h2>")
        body += [_card(r, data_dir, interactive, auto) for r in busy]
        body.append("<h2>New for you</h2>")
    body += [_card(r, data_dir, interactive, auto) for r in rows] or ["<p>No new matching jobs today.</p>"]
    if sent:
        body.append("<h2>Sent by the agent</h2>")
        body += [_card(r, data_dir, interactive, auto) for r in sent]
    if interactive:
        # Served page: the script is a file from the same server, and the key sits on <body>
        body.append("<div id='log'></div>")
        script = "<script src='/static/digest.js'></script>"
        token_attr = f" data-token='{escape(token)}'"
    else:
        script = f"<script>{script_text()}</script>"   # the static file has no server and no buttons
        token_attr = ""
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='referrer' content='no-referrer'>"
            f"<title>Job digest {today}</title><style>{CSS}</style></head><body{token_attr}>{''.join(body)}{script}"
            "</body></html>")


def build_digest(store: Store, data_dir: Path, size: int | None = None) -> Path:
    today = date.today().isoformat()
    out = data_dir / "digests" / f"{today}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_digest(store, data_dir, size), encoding="utf-8")
    return out
