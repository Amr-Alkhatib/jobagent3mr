"""Page scripts that also see inside web components.

Some career sites (SmartRecruiters, which SAP's job site sends you to, and others) build their forms
from web components: the real <input> and <button> sit inside each component's open shadow root,
where document.querySelectorAll does not look. `deep(js)` puts three helpers at the start of a page
script, and the scripts use them instead of document.querySelectorAll / querySelector / getElementById:

- deepAll(sel): every element matching `sel` in the page and in every open shadow root inside it;
- labelFor(el): the <label for=...> of el, looked up where el lives (its shadow root), then the page;
- byId(el, id): the element with that id, the same way (for aria-labelledby).

Closed shadow roots stay closed: nothing here reaches into them. Playwright's own CSS locators already
look into open shadow roots, so a field marked by a script is found again for filling and clicking.
"""
from __future__ import annotations

PRELUDE = r"""
  const deepAll = (sel) => {
    const out = [...document.querySelectorAll(sel)];
    const walk = (root) => {
      for (const host of root.querySelectorAll('*')) {
        if (host.shadowRoot) { out.push(...host.shadowRoot.querySelectorAll(sel)); walk(host.shadowRoot); }
      }
    };
    walk(document);
    return out;
  };
  const byId = (el, id) => {
    const root = el.getRootNode();
    return (root && root.getElementById ? root.getElementById(id) : null) || document.getElementById(id);
  };
  const labelFor = (el) => {
    if (!el.id) return null;
    const sel = `label[for="${CSS.escape(el.id)}"]`;
    const root = el.getRootNode();
    return (root && root.querySelector ? root.querySelector(sel) : null) || document.querySelector(sel);
  };
"""


def deep(js: str) -> str:
    """`js` ("(args) => { ... }") with the helpers above at the start of its body."""
    at = js.index("{", js.index("=>"))
    return js[: at + 1] + PRELUDE + js[at + 1:]
