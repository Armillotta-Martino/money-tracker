"""Languages of the app: the three built in (en, it, th) and the ones the admin adds.

Adding a language (Languages page):
1. the language is written to data/languages.json with status "waiting";
2. on the Pi, scripts/sync_languages.sh (cron, every 5 minutes) runs
   `manage.py build_language --pending` (and, for LibreTranslate only, first
   gives the translator the new language);
3. build_language translates every text of the app (the msgids of the
   built-in Italian catalogue) and every category name - with the AI of .env
   (ledger/ai.py, placeholders checked) or else LibreTranslate - writes
   data/locale/<code>/LC_MESSAGES/django.po/.mo and marks the language
   "ready"; the script restarts the app, which then offers it in Profile.

Corrections: any text of any language can be corrected on the Languages
page. They are written to data/locale/<code>/ (which wins over the built-in
catalogue) and the app reloads its texts.
"""

import html
import json
import os
import re
import signal
from pathlib import Path

import polib
from django.conf import settings

from . import translate

BUILT_IN = {"en": "English", "it": "Italiano", "th": "ไทย"}

# Languages offered on the Languages page, with their own name (the ones
# LibreTranslate also knows; the AI knows all of them).
OFFERED = {
    "ar": "العربية", "bg": "Български", "bn": "বাংলা", "ca": "Català", "cs": "Čeština",
    "da": "Dansk", "de": "Deutsch", "el": "Ελληνικά", "es": "Español", "et": "Eesti",
    "fa": "فارسی", "fi": "Suomi", "fr": "Français", "he": "עברית", "hi": "हिन्दी",
    "hu": "Magyar", "id": "Bahasa Indonesia", "ja": "日本語", "ko": "한국어",
    "lt": "Lietuvių", "lv": "Latviešu", "ms": "Bahasa Melayu", "nb": "Norsk bokmål",
    "nl": "Nederlands", "pl": "Polski", "pt": "Português", "ro": "Română", "ru": "Русский",
    "sk": "Slovenčina", "sl": "Slovenščina", "sv": "Svenska", "tl": "Tagalog",
    "tr": "Türkçe", "uk": "Українська", "ur": "اردو", "vi": "Tiếng Việt", "zh": "中文",
}
# Languages whose words have a single form whatever the number.
ONE_PLURAL = {"id", "ja", "ko", "ms", "th", "vi", "zh"}
PLACEHOLDER = re.compile(r"%\([a-z_]+\)s|%%")


def data_file():
    return Path(settings.DATA_DIR) / "languages.json"


def locale_dir(code):
    return Path(settings.DATA_DIR) / "locale" / code / "LC_MESSAGES"


def added():
    """[{"code", "name", "status"}] of the languages added by the admin."""
    try:
        return json.loads(data_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(items):
    data_file().write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def add(code):
    if code not in OFFERED or code in BUILT_IN:
        raise ValueError(code)
    items = [i for i in added() if i["code"] != code]
    items.append({"code": code, "name": OFFERED[code], "status": "waiting"})
    _save(items)


def remove(code):
    _save([i for i in added() if i["code"] != code])


def set_status(code, status):
    items = added()
    for i in items:
        if i["code"] == code:
            i["status"] = status
    _save(items)


def translator_ready(code):
    """True when the translator can translate English into `code`."""
    from . import ai
    if ai.enabled():
        return True                     # the AI knows every language
    try:
        resp = translate.requests.get(f"{translate.service_url()}/languages", timeout=20)
        resp.raise_for_status()
        return any(lang.get("code") == code for lang in resp.json())
    except Exception:
        return False


def translator_languages():
    """Codes the translator wants (en, it, th + added) - read by the sync script."""
    return ["en", "it", "th"] + [i["code"] for i in added()]


# -- Building a language ------------------------------------------------------------

def _protect(text):
    """Placeholders like %(n)s become empty tags the translator leaves alone."""
    found = PLACEHOLDER.findall(text)
    for n, ph in enumerate(found):
        text = text.replace(ph, f'<b id="p{n}"></b>', 1)
    return text, found


def _restore(text, found):
    text = html.unescape(text)
    for n, ph in enumerate(found):
        text, count = re.subn(rf'<b id="p{n}">\s*</b>', ph.replace("\\", r"\\"), text)
        if count != 1:
            return None                       # placeholder lost: keep English
    return None if "<b" in text else text


def machine(text, target):
    protected, found = _protect(text)
    try:
        resp = translate.requests.post(f"{translate.service_url()}/translate", timeout=60, json={
            "q": protected, "source": "en", "target": target, "format": "html"})
        resp.raise_for_status()
        out = resp.json().get("translatedText")
    except Exception:
        return None
    return _restore(out, found) if out else None


def _ai_translate(texts, code):
    """{English: translation} with the AI (placeholders checked), or None when
    no AI is set (then the old translator is used one text at a time)."""
    from . import ai
    if not ai.enabled():
        return None
    texts = list(dict.fromkeys(t for t in texts if t))
    out = {}
    for start in range(0, len(texts), 40):
        chunk = texts[start:start + 40]
        for attempt in range(3):
            try:
                results = ai.translate_app_texts(chunk, code)
                break
            except ai.RateLimited:
                import time
                time.sleep(30 * (attempt + 1))      # free tier: wait for the next minute
            except ai.AIError:
                results = [None] * len(chunk)
                break
        else:
            results = [None] * len(chunk)
        for text, result in zip(chunk, results):
            if result and sorted(PLACEHOLDER.findall(result)) == sorted(PLACEHOLDER.findall(text)):
                out[text] = result
    return out


def ai_proposals(texts, code):
    """{English: AI translation} for the Languages page, in one request (no
    waiting: the page must answer). Translations that lose a placeholder are
    left out. Raises ai.RateLimited / ai.AIError for the page to show."""
    from . import ai
    texts = list(dict.fromkeys(t for t in texts if t))[:40]
    if not texts:
        return {}
    out = {}
    for text, result in zip(texts, ai.translate_app_texts(texts, code)):
        if result and sorted(PLACEHOLDER.findall(result)) == sorted(PLACEHOLDER.findall(text)):
            out[text] = result
    return out


def build(code, log=print):
    """Translate the whole app into `code` and write its catalogue."""
    from .models import Category
    source = polib.pofile(str(Path(settings.BASE_DIR) / "locale" / "it" / "LC_MESSAGES"
                              / "django.po"))
    po = polib.POFile()
    po.metadata = {
        "Content-Type": "text/plain; charset=UTF-8", "Language": code,
        "Plural-Forms": ("nplurals=1; plural=0;" if code in ONE_PLURAL
                         else "nplurals=2; plural=(n != 1);"),
    }
    done = failed = 0
    entries = [e for e in source if e.msgid]
    ai_texts = _ai_translate([t for e in entries for t in (e.msgid, e.msgid_plural) if t], code)
    for entry in entries:
        new = polib.POEntry(msgid=entry.msgid, msgid_plural=entry.msgid_plural)
        if ai_texts is not None:
            one, many = ai_texts.get(entry.msgid), ai_texts.get(entry.msgid_plural)
            if entry.msgid_plural:
                if one and many:
                    new.msgstr_plural = {0: one} if code in ONE_PLURAL else {0: one, 1: many}
            else:
                new.msgstr = one or ""
        elif entry.msgid_plural:
            one, many = machine(entry.msgid, code), machine(entry.msgid_plural, code)
            if one and many:
                new.msgstr_plural = {0: one} if code in ONE_PLURAL else {0: one, 1: many}
        else:
            new.msgstr = machine(entry.msgid, code) or ""
        if new.msgstr or new.msgstr_plural:
            done += 1
        else:
            failed += 1
        po.append(new)
    folder = locale_dir(code)
    folder.mkdir(parents=True, exist_ok=True)
    po.save(str(folder / "django.po"))
    po.save_as_mofile(str(folder / "django.mo"))
    cats = list(Category.objects.all())
    names = _ai_translate([c.name_en for c in cats], code)
    for cat in cats:
        name = names.get(cat.name_en) if names is not None else machine(cat.name_en, code)
        if name:
            cat.names = {**(cat.names or {}), code: name}
            cat.save(update_fields=["names"])
    set_status(code, "ready")
    log(f"{code}: {done} texts translated, {failed} left in English.")
    return done, failed


# -- Corrections --------------------------------------------------------------------

def catalogue(code):
    """[(msgid, current translation)] of a language, built-in + corrections."""
    paths = [locale_dir(code) / "django.po",
             Path(settings.BASE_DIR) / "locale" / code / "LC_MESSAGES" / "django.po"]
    texts = {}
    source = polib.pofile(str(Path(settings.BASE_DIR) / "locale" / "it" / "LC_MESSAGES"
                              / "django.po"))
    for entry in source:
        if entry.msgid and not entry.msgid_plural:
            texts[entry.msgid] = ""
    for path in reversed(paths):              # corrections last, so they win
        if path.exists():
            for entry in polib.pofile(str(path)):
                if entry.msgid in texts and entry.msgstr:
                    texts[entry.msgid] = entry.msgstr
    return sorted(texts.items(), key=lambda kv: kv[0].lower())


def correct(code, changes):
    """Save {msgid: new text} for `code` and reload the app's texts."""
    folder = locale_dir(code)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "django.po"
    po = polib.pofile(str(path)) if path.exists() else polib.POFile()
    if not path.exists():
        po.metadata = {"Content-Type": "text/plain; charset=UTF-8", "Language": code}
    existing = {e.msgid: e for e in po}
    for msgid, text in changes.items():
        if PLACEHOLDER.findall(msgid) and sorted(PLACEHOLDER.findall(msgid)) != sorted(
                PLACEHOLDER.findall(text)):
            continue                           # would break the page: refuse
        if msgid in existing:
            existing[msgid].msgstr = text
        else:
            po.append(polib.POEntry(msgid=msgid, msgstr=text))
    po.save(str(path))
    po.save_as_mofile(str(folder / "django.mo"))
    reload_texts()


def reload_texts():
    """Ask gunicorn to restart its workers so they read the new texts (no
    effect under the development server)."""
    from django.utils.translation import trans_real
    trans_real._translations = {}
    trans_real._default = None
    try:
        parent = os.getppid()
        # In the container gunicorn is process 1 and the parent of the workers.
        if "gunicorn" in Path(f"/proc/{parent}/cmdline").read_text(errors="ignore"):
            os.kill(parent, signal.SIGHUP)
    except (OSError, AttributeError):
        pass
