"""Machine translation of free text (movement descriptions and notes).

The translator is the AI model set in .env (ledger/ai.py: Groq or Claude),
which keeps names of shops, banks and people as they are and uses the app's
own category words. Without a key, LibreTranslate (TRANSLATE_URL, a private
service next to the app) is used; without either, texts are shown as typed.
Translations made by LibreTranslate are made again by the AI once a key is set.

Every translation is stored once (TextTranslation), so a description like
"ข้าวมันไก่" is translated a single time for each language. New texts are
translated right after they are saved; the `translate_texts` command (cron)
catches up with older ones.
"""

import hashlib
import logging
import os
import threading

import requests
from django.conf import settings
from django.db import transaction as db

log = logging.getLogger(__name__)
TIMEOUT = 20


def service_url():
    return os.environ.get("TRANSLATE_URL", "").rstrip("/")


def enabled():
    from . import ai
    return ai.enabled() or bool(service_url())


def text_hash(text):
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()


def target_languages():
    """The languages people use (Profile), so nothing is translated for nobody;
    every app language when no one has chosen yet."""
    from .models import Profile
    codes = [code for code, _name in settings.LANGUAGES]
    used = set(Profile.objects.values_list("language", flat=True))
    return [c for c in codes if c in used] or codes


def _good_enough(row_engine):
    """A stored translation is kept, unless it is LibreTranslate's and the AI is set."""
    from . import ai
    return bool(row_engine) or not ai.enabled()


def call(text, source, target):
    """(translated text, detected source language) or (None, None)."""
    if not enabled() or not text.strip():
        return None, None
    try:
        resp = requests.post(f"{service_url()}/translate", timeout=TIMEOUT, json={
            "q": text, "source": source or "auto", "target": target, "format": "text"})
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as e:
        log.warning("translation failed: %s", e)
        return None, None
    detected = (data.get("detectedLanguage") or {}).get("language") or source
    return data.get("translatedText"), detected


def ensure(text, source=""):
    """Translate `text` into every language that is missing. Returns how
    many translations were added."""
    from . import ai
    from .models import TextTranslation
    text = (text or "").strip()
    if not text:
        return 0
    if ai.enabled():
        try:
            return ensure_many([text])
        except ai.AIError as e:
            log.warning("AI translation failed: %s", e)
            return 0
    h = text_hash(text)
    have = set(TextTranslation.objects.filter(source_hash=h).values_list("target", flat=True))
    added = 0
    for target in target_languages():
        if target in have:
            continue
        translated, detected = call(text, source, target)
        if translated is None:
            break                                    # service down: try later
        if detected == target:
            translated = text                        # already in that language
        TextTranslation.objects.get_or_create(
            source_hash=h, target=target,
            defaults={"source_lang": detected or "", "text": translated[:1000]})
        added += 1
    return added


BATCH = 8       # small batches: the free model mixes entries up in big ones


def missing(texts):
    """{target: [texts]} still to translate (or to make again with the AI)."""
    from .models import TextTranslation
    hashes = {text_hash(t): t for t in texts}
    done = {}
    for h, target, eng in (TextTranslation.objects.filter(source_hash__in=hashes)
                           .values_list("source_hash", "target", "engine")):
        if _good_enough(eng):
            done.setdefault(h, set()).add(target)
    todo = {}
    for target in target_languages():
        todo[target] = [t for h, t in hashes.items() if target not in done.get(h, set())]
    return {k: v for k, v in todo.items() if v}


def ensure_many(texts, background=False):
    """Translate with the AI, a batch at a time. A text the AI gets wrong (a
    changed name, or a whole answer in the wrong shape) is asked again on its
    own; if it fails again its original is stored (shown as typed, never asked
    again). Raises ai.AIError (and ai.RateLimited) to the caller, keeping what
    was already saved. `background`: stop (ai.Reserved) before a batch once
    the part of today's AI kept for voice entry is reached."""
    from . import ai
    from .models import TextTranslation
    texts = list(dict.fromkeys(t.strip() for t in texts if t and t.strip()))
    added = 0

    def save(text, target, translated, detected):
        TextTranslation.objects.update_or_create(
            source_hash=text_hash(text), target=target,
            defaults={"source_lang": detected, "text": translated[:1000],
                      "engine": ai.engine()})

    def ask(chunk, target):
        """Like ai.translate_many, but an answer in the wrong shape counts as
        "nothing returned", so each text is asked again on its own."""
        try:
            return ai.translate_many(chunk, target)
        except ai.BadAnswer as e:
            log.warning("AI answer unusable (%d texts): %s", len(chunk), e)
            return [None] * len(chunk)

    for target, todo in missing(texts).items():
        for start in range(0, len(todo), BATCH):
            if background and not ai.background_allowed():
                raise ai.Reserved()
            chunk = todo[start:start + BATCH]
            for text, result in zip(chunk, ask(chunk, target)):
                if result is None:
                    result = ask([text], target)[0] or (text, "")
                save(text, target, *result)
                added += 1
    return added


def ensure_later(*texts, source=""):
    """Translate after the current database transaction, without making the
    user wait (a small background thread)."""
    texts = [t for t in texts if t and t.strip()]
    if not texts or not enabled():
        return

    def work():
        from django.db import Error as DatabaseError
        from django.db import connection

        from . import ai
        try:
            if ai.enabled():
                ensure_many(texts, background=True)   # in batches, like the nightly job
            else:
                for t in texts:
                    ensure(t, source)
        except ai.Reserved:
            log.info("Background translation waits: the rest of today's AI is kept for voice entry.")
        except ai.RateLimited as e:
            # Stop at once: the rest waits for the nightly job (no burst of requests).
            log.warning("Background translation stopped by the AI limit (%s): "
                        "the nightly job continues.", "of the day" if e.daily else "of the minute")
        except ai.AIError as e:
            log.warning("Background translation failed: %s", e)
        except DatabaseError as e:
            # Usually the app restarting (a deploy) while the thread runs.
            log.warning("Background translation stopped, database not available: %s", e)
        except Exception:                             # never break a save
            log.exception("background translation failed")
        finally:
            if threading.current_thread() is not threading.main_thread():
                connection.close()                    # this thread's own connection

    db.on_commit(lambda: threading.Thread(target=work, daemon=True).start())


def lookup(texts, target):
    """{original text: translation in `target`} for the texts already
    translated (only when the original is in another language)."""
    from .models import TextTranslation
    hashes = {text_hash(t): t for t in texts if t and t.strip()}
    if not hashes:
        return {}
    found = {}
    for row in TextTranslation.objects.filter(source_hash__in=hashes, target=target):
        original = hashes[row.source_hash]
        # An AI translation equal to the original means "already in that language";
        # LibreTranslate rows also say which language it detected.
        if row.text and row.text != original and (row.engine or row.source_lang != target):
            found[original] = row.text
    return found


SEARCH_MIN = 2          # letters before translations are searched too


def search_ids(qs, query):
    """Ids of the movements in `qs` whose description, bank text or note has a
    translation (in any language) containing `query`: the list shows the
    translation, so "Makro" must find a movement written only in Thai. Give
    `qs` without the movements already found by their own texts: the ids go
    into the SQL as parameters (SQLite takes 32,766)."""
    from .models import TextTranslation
    if len(query.strip()) < SEARCH_MIN:
        return []
    hashes = set(TextTranslation.objects.filter(text__icontains=query)
                 .values_list("source_hash", flat=True))
    if not hashes:
        return []
    ids = []
    rows = qs.values_list("pk", "description", "bank_description", "note")
    for pk, *texts in rows.iterator(chunk_size=2000):
        if any(t and t.strip() and text_hash(t) in hashes for t in texts):
            ids.append(pk)
    return ids


def bank_text(tx):
    """The bank's own text when it is not already the description (that one
    is translated as the description), else ""."""
    bank = (tx.bank_description or "").strip()
    return bank if bank and bank != (tx.description or "").strip() else ""


def attach(transactions, target):
    """Add `shown_description` / `shown_note` / `shown_bank` (translated when
    available), `translated` (description or note translated) and
    `bank_translated` to each movement."""
    rows = list(transactions)
    texts = set()
    for t in rows:
        texts.update((t.description or t.bank_description, t.note, bank_text(t)))
    table = lookup(texts, target)
    for t in rows:
        original = t.description or t.bank_description
        t.shown_description = table.get(original, original)
        t.shown_note = table.get(t.note, t.note)
        t.translated = original in table or t.note in table
        t.shown_bank = table.get(t.bank_description.strip(), t.bank_description) if t.bank_description else ""
        t.bank_translated = t.shown_bank != t.bank_description and bool(t.bank_description)
    return rows


def ensure_shown(transactions):
    """Translate, in the background, the bank texts of the movements on the
    page being looked at that have no translation yet (older ones wait for
    the nightly job otherwise). Each text is asked at most once an hour."""
    from django.core.cache import cache
    if not enabled():
        return
    texts = {bank_text(t) for t in transactions} - {""}
    if not texts:
        return
    waiting = set()
    for items in missing(sorted(texts)).values():
        waiting.update(items)
    keys = {f"tr-asked:{text_hash(t)}": t for t in waiting}
    asked = cache.get_many(list(keys))
    new = [t for k, t in keys.items() if k not in asked]
    if new:
        cache.set_many({k: 1 for k, t in keys.items() if t in new}, 3600)
        ensure_later(*new)
