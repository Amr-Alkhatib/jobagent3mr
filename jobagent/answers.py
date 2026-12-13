"""Required form questions your profile has no answer for: Apply for me asks them in the terminal.

When a required field is still empty after the form was filled from your profile, Apply for me shows
the question (and the choices, for a dropdown or radio buttons), you type the answer, and it goes into
the form. It then asks "Use this answer when another form asks the same? [Y/n]": yes keeps it in
data/form_answers.json on your computer, and the next form with the same question gets it without
asking. [Enter] on a question leaves that field to you in the browser window.

Never for passwords, files or checkboxes: passwords come only from the credential store, files only
from the app's folders, and boxes follow the consent rules in autoapply.py.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ASK_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const text = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = text(l); }
    if (!t) { const l = el.closest('label'); if (l) t = text(l); }
    if (!t && el.getAttribute('aria-labelledby')) t = el.getAttribute('aria-labelledby').split(' ').map(id => text(document.getElementById(id))).join(' ');
    return (t || el.getAttribute('aria-label') || el.placeholder || el.name || el.id || '').trim().slice(0, 200);
  };
  const out = [];
  const radios = new Set();
  let i = 0;
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const req = el.required || el.getAttribute('aria-required') === 'true';
    if (!req || el.disabled || el.readOnly) continue;
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'checkbox', 'file', 'password', 'image', 'reset'].includes(type)) continue;
    if (!vis(el)) continue;
    if (type === 'radio') {
      if (!el.name || radios.has(el.name)) continue;
      radios.add(el.name);
      const group = [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)];
      if (group.some(r => r.checked)) continue;
      const box = el.closest('fieldset, [role=radiogroup]');
      let q = box ? text(box.querySelector('legend')) || box.getAttribute('aria-label') || '' : '';
      if (!q && box && box.getAttribute('aria-labelledby')) q = text(document.getElementById(box.getAttribute('aria-labelledby')));
      const options = group.map(r => { const idx = 'ask' + (i++); r.setAttribute('data-jobagent-ask', idx); return {idx, label: labelOf(r) || r.value}; });
      out.push({kind: 'radio', question: (q || el.name).slice(0, 200), options});
      continue;
    }
    if ((el.value || '').trim()) continue;
    const idx = 'ask' + (i++);
    el.setAttribute('data-jobagent-ask', idx);
    if (el.tagName === 'SELECT') {
      out.push({kind: 'select', idx, question: labelOf(el), options: [...el.options].map(o => ({idx: '', label: (o.text || '').trim()}))});
    } else {
      out.push({kind: el.tagName === 'TEXTAREA' ? 'textarea' : 'text', idx, type, question: labelOf(el), options: []});
    }
  }
  return out;
}
"""

def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9äöüß]+", " ", (text or "").lower().replace("*", " ")).split())


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "form_answers.json"


def load(data_dir: Path) -> dict:
    try:
        data = json.loads(_path(data_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(data_dir: Path, question: str, answer: str) -> None:
    data = load(data_dir)
    data[_norm(question)] = {"question": question, "answer": answer}
    _path(data_dir).parent.mkdir(parents=True, exist_ok=True)
    _path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _choose(options: list[str], answer: str) -> str | None:
    """The option for `answer`: its number in the list, or its text (as browser.pick_option matches)."""
    from .browser import pick_option

    answer = answer.strip()
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1]
    return pick_option(options, answer)


def _put(frame, field: dict, answer: str) -> bool:
    try:
        if field["kind"] == "radio":
            idx = next(o["idx"] for o in field["options"] if o["label"] == answer)
            frame.locator(f'[data-jobagent-ask="{idx}"]').check()
        elif field["kind"] == "select":
            frame.locator(f'[data-jobagent-ask="{field["idx"]}"]').select_option(label=answer)
        else:
            frame.locator(f'[data-jobagent-ask="{field["idx"]}"]').fill(answer)
        return True
    except Exception:
        return False


def ask_required(page, ask, data_dir: Path, typed: list | None = None) -> list[str]:
    """Asks for every required field that is still empty, puts your answers into the form, and keeps
    the ones you want for later forms. Returns the questions you left for the browser window."""
    from .browser import _PLACEHOLDER_OPTION, _frames
    from .gaps import _ask_once, _yes

    typed = [] if typed is None else typed
    saved = load(data_dir)
    left: list[str] = []
    for frame in _frames(page):
        try:
            fields = frame.evaluate(ASK_JS)
        except Exception:
            continue
        for field in fields:
            question = field["question"] or "(a field without a label)"
            options = [o["label"] for o in field["options"] if o["label"] and not _PLACEHOLDER_OPTION.match(o["label"]) and o["label"] != "..."]
            if field["kind"] in ("select", "radio") and not options:
                left.append(question)
                continue
            known = (saved.get(_norm(question)) or {}).get("answer")
            if known and field["kind"] in ("select", "radio"):
                known = _choose(options, known)
            if known and _put(frame, field, known):
                print(f"  {question[:70]}: {known} (your earlier answer)")
                typed.append({"label": question[:120], "key": "your_answer", "value": known})
                continue
            print(f"\nThe form asks (required): {question}")
            for n, label in enumerate(options, 1):
                print(f"  {n}) {label}")
            answer = None
            for _ in range(3):
                reply = _ask_once(ask, ("Your choice (number or text)" if options else "Your answer")
                                  + " ([Enter] = you fill it in the browser window): ")
                if reply is None or not reply.strip():
                    break
                answer = _choose(options, reply) if options else reply.strip()
                if answer:
                    break
                print("  That is not one of the choices.")
            if not answer or not _put(frame, field, answer):
                left.append(question)
                continue
            typed.append({"label": question[:120], "key": "your_answer", "value": answer})
            if _yes(ask, "Use this answer when another form asks the same?",
                    default=len(answer) <= 80 and field["kind"] != "textarea") is True:
                remember(data_dir, question, answer)
                saved = load(data_dir)
    return left
