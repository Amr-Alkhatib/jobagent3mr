"""What the filler tells you after filling a page (formcheck.py): a showing captcha, empty required
fields, a confirmation page. "Open and fill form" and "Apply for me" both use these checks."""
from jobagent import formcheck
from jobagent.browser import fill_page

from .test_browser import page_with, pw  # noqa: F401  (fixtures)


FORM = """<!DOCTYPE html><html><body><form id=f onsubmit="event.preventDefault();
  document.body.innerHTML='<h1>Vielen Dank für Ihre Bewerbung!</h1>';">
<label for=fn>Vorname *</label><input id=fn name=firstName required>
<label for=ln>Nachname *</label><input id=ln name=lastName required>
{extra}
<label><input type=checkbox id=privacy required> Ich habe die Datenschutzerklärung gelesen und willige ein. *</label>
<button type=submit>Bewerbung absenden</button></form>{captcha}</body></html>"""


def _form(extra="", captcha=""):
    return FORM.replace("{extra}", extra).replace("{captcha}", captcha)


def test_a_showing_captcha_is_reported_never_clicked(pw, tmp_path):  # noqa: F811
    captcha = ("<div class='g-recaptcha' style='width:300px;height:80px;background:#eee' "
               "onclick=\"document.title='CAPTCHA-CLICKED'\">I'm not a robot</div>")
    ctx, page = page_with(pw, tmp_path, _form(captcha=captcha))
    assert any("captcha" in line.lower() for line in formcheck.todo_after_fill(page))
    assert page.title() != "CAPTCHA-CLICKED"
    ctx.close()


def test_invisible_recaptcha_badge_and_sitekey_button_need_nothing_from_you(pw, tmp_path):  # noqa: F811
    badge = ("<div class='grecaptcha-badge' style='position:fixed;right:0;bottom:0;width:256px;height:60px'>"
             "<iframe src='about:blank?size=invisible' width=256 height=60></iframe></div>"
             "<div style='visibility:hidden;position:absolute;top:-10000px'>"
             "<iframe title='recaptcha challenge' width=400 height=580></iframe></div>")
    html = _form(captcha=badge).replace("<button type=submit>", "<button type=submit class=g-recaptcha data-sitekey=abc>")
    ctx, page = page_with(pw, tmp_path, html)
    assert not formcheck.captcha_visible(page)
    ctx.close()


def test_empty_required_fields_are_listed_and_boxes_stay_unticked(pw, tmp_path):  # noqa: F811
    extra = "<label for=q>Lieblingsfarbe *</label><input id=q name=color required>"
    ctx, page = page_with(pw, tmp_path, _form(extra=extra))
    fill_page(page, {"first_name": "Max", "last_name": "Mustermann"}, {})
    todo = " ".join(formcheck.todo_after_fill(page))
    assert "Lieblingsfarbe" in todo and "Vorname" not in todo
    assert not page.is_checked("#privacy")                               # consent is always yours
    assert "Vielen Dank" not in page.inner_text("body")                   # never submitted
    ctx.close()


def test_a_confirmation_page_is_recognised(pw, tmp_path):  # noqa: F811
    ctx, page = page_with(pw, tmp_path, "<html><body><h1>Vielen Dank für Ihre Bewerbung!</h1></body></html>")
    assert formcheck.page_confirms(page)
    page.set_content("<html><body><form><input></form></body></html>")
    assert not formcheck.page_confirms(page)
    ctx.close()


def test_autoapply_uses_the_same_checks():
    from jobagent import autoapply
    assert autoapply.captcha_visible is formcheck.captcha_visible
    assert autoapply.required_missing is formcheck.required_missing and autoapply.shoot is formcheck.shoot
