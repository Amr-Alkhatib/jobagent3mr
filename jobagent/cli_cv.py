"""`jobagent cv` and `jobagent canva`: CV polishing and tailoring (Canva or a local PDF)."""
from __future__ import annotations

import json
from pathlib import Path

from .cli_common import _drafter, _job, _letter_files, _store

def decide_canva(s, prompt: str | None, ask=input) -> bool:
    """use_canva true -> Canva. False -> only if the request mentions Canva, then offer to switch it on."""
    from .config import set_config_value

    if bool(s.section("use_canva", default=True)):
        return True
    if prompt and "canva" in prompt.lower():
        print("use_canva is false, but your request mentions Canva, so this run uses Canva.")
        if ask("Set use_canva back to true for next time? [y/N] ").strip().lower() == "y":
            set_config_value(s.root, "use_canva", "true")
            print("use_canva is now true in config.yaml.")
        return True
    return False


MAX_PDF_BYTES = 25 * 1024 * 1024


def _download(url: str, out: Path) -> Path | None:
    """Downloads the Canva export. Only https (redirects too), at most 25 MB, and it must really be a
    PDF; anything else is thrown away instead of becoming your CV."""
    import httpx

    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.Client(timeout=60, follow_redirects=False) as http:
            for _ in range(5):
                if not url.startswith("https://"):
                    print("The Canva export link is not https; open the design link instead.")
                    return None
                with http.stream("GET", url) as resp:
                    if resp.is_redirect:
                        url = str(resp.url.join(resp.headers.get("location", "")))
                        continue
                    resp.raise_for_status()
                    data = b""
                    for chunk in resp.iter_bytes():
                        data += chunk
                        if len(data) > MAX_PDF_BYTES:
                            print("The Canva export is larger than 25 MB; open the design link instead.")
                            return None
                break
            else:
                print("The Canva export link redirected too often; open the design link instead.")
                return None
    except httpx.HTTPError as exc:
        print(f"Could not download the PDF ({exc}); open the design link instead.")
        return None
    if not data.startswith(b"%PDF-"):
        print("The Canva export is not a PDF, so it was not saved as your CV; open the design link instead.")
        return None
    out.write_bytes(data)
    return out


def _report_canva(res: dict, pdf: Path | None) -> None:
    print(f"Canva: worked on a copy of '{res['source_design']}' -> '{res['new_design_title']}'")
    if res.get("new_design_url"):
        print(f"Open it: {res['new_design_url']}")
    if pdf:
        print(f"PDF: {pdf}")
    for c in res.get("changes", []):
        print(f"  changed: {c}")
    for c in res.get("suggestions_not_applied", []):
        print(f"  idea: {c}")
    for c in res.get("problems", []):
        print(f"  problem: {c}")


def cmd_cv(s, args):
    from datetime import date

    from .db import row_to_job
    from .documents import cv_html, html_to_pdf

    out_dir = s.data_dir / "cv"
    out_dir.mkdir(parents=True, exist_ok=True)
    use_canva = decide_canva(s, args.prompt)
    design = s.section("canva_cv_design", default="") or ""
    row = None
    if args.action == "tailor":
        if not args.id:
            raise SystemExit("Usage: jobagent cv tailor <job id>")
        row = _job(_store(s), args.id)

    if use_canva:
        job = row_to_job(row) if row else None
        from .canva_guard import CanvaSafetyError
        try:
            res = _drafter(s).canva_cv(args.action, design, args.prompt or "", job,
                                       label=row["key"][:8] if row else "")
        except CanvaSafetyError as exc:
            raise SystemExit(str(exc)) from exc
        target = (s.data_dir / "applications" / row["key"] / "CV_tailored.pdf" if row
                  else out_dir / f"CV_polished_{date.today().isoformat()}.pdf")
        pdf = _download(res.get("export_pdf_url", ""), target)
        (target.with_suffix(".txt")).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        _report_canva(res, pdf)
        if row and pdf:
            print("`jobagent apply` uses this tailored CV for that job. Delete the PDF to go back to your normal CV.")
        return

    if args.action == "polish":
        res = _drafter(s).polish_cv()
        lines = [f"# CV review, {date.today().isoformat()}", "", res["overall"], "", "## Suggestions"]
        for x in res["suggestions"]:
            lines += [f"### {x['section']}", f"- **Now:** {x['current']}", f"- **Better:** {x['suggested']}",
                      f"- **Why:** {x['why']}", ""]
        lines += ["## Issues", *[f"- {i}" for i in res["issues"]]]
        out = out_dir / f"cv_review_{date.today().isoformat()}.md"
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"CV review: {out}")
        return
    cv = _drafter(s).tailor_cv(row_to_job(row))
    out = s.data_dir / "applications" / row["key"] / "CV_tailored.pdf"
    html_to_pdf(cv_html(cv), out, s.section("browser", "channel", default="msedge"))
    (out.parent / "CV_tailored_changes.txt").write_text("\n".join(cv["changes"]), encoding="utf-8")
    print(f"Tailored CV: {out}\nWhat changed: {out.parent / 'CV_tailored_changes.txt'}\n"
          "Check it; `jobagent apply` uses it instead of your normal CV while it exists.")


def cmd_canva(s, args):
    r = _job(_store(s), args.id)
    text, _ = _letter_files(s, r)
    prompt = (
        "Using the Canva connector, create a one-page A4 cover letter design (clean, professional, "
        "Times-like serif, black text, no photos) and fill it with exactly this content. Do not change the wording.\n\n"
        f"Sender: {s.profile.get('name')}, {s.profile.get('city')}, {s.profile.get('email')} · {s.profile.get('phone')}\n"
        f"Recipient: {(r.get('draft') or {}).get('company_name') or r.get('company')}\n"
        f"Subject: {(r.get('draft') or {}).get('subject', '')}\n\n{text}\n\nThen export it as PDF."
    )
    out = s.data_dir / "applications" / r["key"] / "canva_prompt.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(prompt, encoding="utf-8")
    print(f"Canva prompt saved to {out}.\nPaste it into Claude (Desktop or claude.ai) with the Canva connector on. "
          "That keeps your Canva sign-in inside Claude instead of in this tool.")
