"""AI model used to translate texts and to understand voice entries.

Chosen in .env on the Pi (the key never goes in the database or a web page):

    AI_PROVIDER=groq          groq (free, with rate limits) or anthropic (Claude, paid)
    AI_API_KEY=...            from console.groq.com/keys or console.anthropic.com
    AI_MODEL=                 optional: another model of the same provider

Without a key everything still works: texts are shown as typed (or translated
by LibreTranslate when TRANSLATE_URL is set) and voice entry uses the rules
in voice.py.

Every call asks for JSON that follows a schema, so the answer is always
machine-readable. Rate limits raise RateLimited: the cron jobs stop and
continue on the next run.

Groq's free tier allows about 8,000 tokens a minute and 200,000 "a day", where
a day is the last 24 hours (rolling), not the calendar day. Every call is
counted in AIUsage per UTC day and hour (`record`), so `last_24h` sums the same
window Groq does; when Groq refuses a request it says how much it counted, and
that number wins when it is higher. Background work (translations) stops
before the last AI_RESERVED_TOKENS (`background_allowed`, `Reserved`), so
voice entry keeps working on a busy day.
"""

import json
import logging
import os
import re

import requests

log = logging.getLogger(__name__)

DEFAULT_MODELS = {
    "groq": "openai/gpt-oss-120b",
    "anthropic": "claude-haiku-5-5",
}
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
TIMEOUT = 90


class AIError(Exception):
    pass


class BadAnswer(AIError):
    """The model answered, but not in the JSON asked for (cut off, invalid, or
    rejected by Groq's schema check). A smaller request usually works."""


class RateLimited(AIError):
    """Too many requests or tokens. `daily` = the limit of the day (wait for
    tomorrow); otherwise the one of the minute (wait a minute)."""

    def __init__(self, message, daily=False):
        super().__init__(message)
        self.daily = daily


class Reserved(RateLimited):
    """Background work stops here: the rest of today's AI is kept for what
    people do on the pages (voice entry). Treated like the daily limit."""

    def __init__(self, message="the rest of today's AI is kept for voice entry"):
        super().__init__(message, daily=True)


def provider():
    name = os.environ.get("AI_PROVIDER", "").strip().lower()
    if name in DEFAULT_MODELS and os.environ.get("AI_API_KEY", "").strip():
        return name
    return ""


def enabled():
    return bool(provider())


def model():
    return os.environ.get("AI_MODEL", "").strip() or DEFAULT_MODELS.get(provider(), "")


def engine():
    """Stored with each translation, e.g. "groq:openai/gpt-oss-120b"."""
    return f"{provider()}:{model()}"[:60]


def last_24h(now=None, name=None):
    """(tokens, requests) of the last 24 hours with this provider (all its
    models), the window of Groq's "per day" limits, by whole UTC hours.

    The app's own count can be short (use before it counted, requests Groq
    refused without saying their size). So when Groq itself said how much was
    used (when it refused a request, in the last 24 hours), that number counts
    too, less what the app saw leave the window since then: the higher of the
    two is used. It errs on the side of "used", which keeps voice entry safe."""
    from datetime import datetime, timedelta, timezone as dt_timezone

    from .models import AIUsage
    now = now or datetime.now(dt_timezone.utc)
    hour = timedelta(hours=1)
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    buckets = {}                       # start of the UTC hour: [tokens, requests]
    groq = None
    for row in AIUsage.objects.filter(day__gte=now.date() - timedelta(days=2),
                                      provider=name or provider()):
        for h, (t, r) in (row.by_hour or {}).items():
            start = datetime(row.day.year, row.day.month, row.day.day, int(h),
                             tzinfo=dt_timezone.utc)
            b = buckets.setdefault(start, [0, 0])
            b[0] += t
            b[1] += r
        if row.groq_used_at and now - row.groq_used_at < 24 * hour:
            if groq is None or row.groq_used_at > groq[1]:
                groq = (row.groq_used, row.groq_used_at)

    def total(first, last, i=0):
        return sum(v[i] for start, v in buckets.items() if first <= start <= last)

    tokens = total(this_hour - 23 * hour, this_hour)
    requests = total(this_hour - 23 * hour, this_hour, 1)
    if groq:
        said_hour = groq[1].replace(minute=0, second=0, microsecond=0)
        gone = total(said_hour - 23 * hour, this_hour - 24 * hour)
        tokens = max(tokens, groq[0] - gone)
    return tokens, requests


def background_allowed():
    """May background work (translating old texts) use the AI now? Not once
    the last 24 hours reach the daily limit minus AI_RESERVED_TOKENS, so
    voice entry still works on a busy day. Only Groq has a daily limit to share."""
    from django.conf import settings
    if provider() != "groq":
        return True
    return last_24h()[0] < settings.AI_DAILY_TOKENS - settings.AI_RESERVED_TOKENS


def record(input_tokens=0, output_tokens=0, limited=False, daily=False, headers=None,
           groq_used=None):
    """Count one call in AIUsage (today, UTC, and its hour). Never lets the call fail."""
    try:
        from datetime import datetime, timezone as dt_timezone

        from django.db import transaction
        from django.db.models import F

        from .models import AIUsage
        now = datetime.now(dt_timezone.utc)
        from django.db import IntegrityError
        key = {"day": now.date(), "provider": provider(), "model": model()[:80]}
        try:
            with transaction.atomic():
                AIUsage.objects.get_or_create(**key)
        except IntegrityError:
            pass                       # another process created today's row just now
        with transaction.atomic():
            row = AIUsage.objects.get(**key)
            hours = dict(row.by_hour or {})
            t, r = hours.get(str(now.hour), [0, 0])
            hours[str(now.hour)] = [t + int(input_tokens or 0) + int(output_tokens or 0), r + 1]
            changes = {"by_hour": hours, "requests": F("requests") + 1,
                       "input_tokens": F("input_tokens") + int(input_tokens or 0),
                       "output_tokens": F("output_tokens") + int(output_tokens or 0)}
            if limited:
                changes.update(limited=F("limited") + 1, last_limit_at=now,
                               last_limit_daily=daily)
            if groq_used is not None:
                changes.update(groq_used=groq_used, groq_used_at=now)
            for field, header in (("remaining_requests", "x-ratelimit-remaining-requests"),
                                  ("limit_requests", "x-ratelimit-limit-requests")):
                value = (headers or {}).get(header)
                if value and str(value).isdigit():
                    changes[field] = int(value)
            AIUsage.objects.filter(pk=row.pk).update(**changes)
    except Exception:  # noqa: BLE001 - usage numbers are a nice-to-have
        log.warning("AI usage not recorded", exc_info=True)


def ask_json(system, user, schema, max_tokens=8000, effort="low"):
    """Send one request and return the JSON answer (a dict). `effort`: how much
    the model thinks first (low / medium / high)."""
    name = provider()
    if name == "groq":
        return _groq(system, user, schema, max_tokens, effort)
    if name == "anthropic":
        return _anthropic(system, user, schema, max_tokens, effort)
    raise AIError("No AI provider configured (AI_PROVIDER / AI_API_KEY).")


def _groq(system, user, schema, max_tokens, effort="low"):
    body = {
        "model": model(),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "answer", "strict": True, "schema": schema}},
        "max_completion_tokens": max_tokens,
    }
    if model().startswith("openai/gpt-oss"):
        body["reasoning_effort"] = effort
    try:
        resp = requests.post(GROQ_URL, json=body, timeout=TIMEOUT, headers={
            "Authorization": f"Bearer {os.environ['AI_API_KEY'].strip()}"})
    except requests.RequestException as e:
        raise AIError(f"Groq not reachable: {e}") from e
    if resp.status_code == 429:
        daily = "per day" in resp.text
        # "... tokens per day (TPD): Limit 200000, Used 199734, Requested 2130"
        used = re.search(r"per day \(TPD\): Limit \d+, Used (\d+)", resp.text)
        record(limited=True, daily=daily, headers=resp.headers,
               groq_used=int(used.group(1)) if used else None)
        raise RateLimited(f"Groq rate limit: {resp.text[:300]}", daily=daily)
    if resp.status_code == 400 and "json_validate_failed" in resp.text:
        # Groq counts these tokens but does not say how many: a rough guess
        # (about 3 characters a token for the question, the answer cut short).
        record(len(system + user) // 3, max_tokens // 4)
        raise BadAnswer(f"Groq answer did not match the schema: {resp.text[:200]}")
    if resp.status_code != 200:
        raise AIError(f"Groq error {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
        choice = data["choices"][0]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise AIError(f"Groq answer not understood: {e}") from e
    usage = data.get("usage") or {}
    record(usage.get("prompt_tokens"), usage.get("completion_tokens"), headers=resp.headers)
    if choice.get("finish_reason") == "length":
        raise BadAnswer("Groq answer cut off (too long).")
    try:
        return json.loads(choice["message"]["content"])
    except (ValueError, KeyError, TypeError) as e:
        raise BadAnswer(f"Groq answer not understood: {e}") from e


def _anthropic(system, user, schema, max_tokens, effort="low"):
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["AI_API_KEY"].strip(),
                                 timeout=TIMEOUT, max_retries=1)
    try:
        response = client.messages.create(
            model=model(),
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort,
                           "format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.RateLimitError as e:
        record(limited=True)
        raise RateLimited(f"Claude rate limit: {e}") from e
    except anthropic.APIStatusError as e:
        raise AIError(f"Claude error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AIError(f"Claude not reachable: {e}") from e
    usage = getattr(response, "usage", None)
    record(getattr(usage, "input_tokens", 0), getattr(usage, "output_tokens", 0))
    if response.stop_reason == "refusal":
        raise AIError("Claude stopped: refusal")
    if response.stop_reason == "max_tokens":
        raise BadAnswer("Claude answer cut off (too long).")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except ValueError as e:
        raise BadAnswer(f"Claude answer not understood: {e}") from e


# -- Translation ------------------------------------------------------------------

LANGUAGE_NAMES = {"en": "English", "it": "Italian", "th": "Thai"}

TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"i": {"type": "integer"},
                       "lang": {"type": "string"},
                       "text": {"type": "string"}},
        "required": ["i", "lang", "text"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}


def language_name(code):
    if code in LANGUAGE_NAMES:
        return LANGUAGE_NAMES[code]
    from .languages import OFFERED
    return OFFERED.get(code, code)


def _category_glossary(texts, target):
    """App category names (English / Italian -> target) that are the whole
    category part of an entry ("Hobbies – PayPal to Fineco" -> Hobbies), so
    translations use the same words as the rest of the app. Only whole names:
    "Food" must not turn "Fast Food" into "Fast Cibo"."""
    from .models import Category
    heads = {t.split(" – ")[0].split(" - ")[0].strip().lower() for t in texts}
    lines = []
    for cat in Category.objects.all():
        theirs = {"en": cat.name_en, "it": cat.name_it, "th": cat.name_th}.get(target)             or (cat.names or {}).get(target)
        if not theirs:
            continue
        for source in {cat.name_en, cat.name_it}:
            if source and source.lower() in heads and source != theirs:
                lines.append(f"{source} = {theirs}")
    return sorted(set(lines))


CAPS = re.compile(r"\b[A-Z][A-Z0-9]{2,}\b")


THAI = re.compile(r"[\u0e00-\u0e7f]")


def invented_name(original, translated):
    """True when the translation has a capital-letter name (ENAC, AGIP…) that is
    not in the original: the model changed a name (seen: ENAC -> ENGL).
    From Thai script, names written in Latin letters are new (ปตท. -> PTT):
    then only the Latin names of the original must still be there."""
    if THAI.search(original) and not THAI.search(translated):
        target = translated.upper()
        return any(word not in target for word in CAPS.findall(original))
    source = original.upper()
    return any(word not in source for word in CAPS.findall(translated))


def translate_many(texts, target):
    """[(translation, detected language)] in the order of `texts` (None for a
    text the model did not return, or whose names it changed).

    Small batches (translate.BATCH) and some thinking ("medium"): with many
    texts at once the free model mixes words between entries."""
    glossary = _category_glossary(texts, target)
    name = language_name(target)
    system = (
        f"You translate entries of a personal finance app into {name}. An entry is "
        "usually 'Category – detail' typed by the user in English or Italian, or a "
        "bank's description.\n"
        "- Translate the meaning of every ordinary word: the category, and in the detail "
        "words like to, from, salary, trip, year, smartphone, license, pool, movement, "
        "month names (Feb = February), Mom.\n"
        "- Keep exactly as written, letter by letter, only proper names and codes: "
        "people (Luca, Marco), shops, brands, banks and apps (Hype, Fineco, PayPal, AGIP, "
        "Lidl, Grab, ENAC), numbers. Fix obvious typos of names you recognise "
        "(Fienco = Fineco).\n"
        "- Keep ' – ' between category and detail.\n"
        + ("" if target == "th" else
           "- Thai script never stays: translate Thai words, and write Thai names of "
           "shops, places and people in Latin letters (their usual English spelling: "
           "ปตท. = PTT, เซเว่น อีเลฟเว่น = 7-Eleven, นาย/นาง/น.ส. = Mr/Mrs/Ms, "
           "ชื่อบัญชี = account name, หจก. = Ltd. Part.). Example: 'ชาเขียวมัจฉะ' -> "
           "'tè verde matcha' | 'matcha green tea'.\n")
        + "- Short and natural, like a label in a banking app. Thai: no spaces between "
        "Thai words, but keep spaces around Latin names and around ' – '.\n"
        "- If the whole entry is already in the target language, return it unchanged.\n"
        "- Translate each entry on its own: never use words from another entry.\n"
        "Examples into Italian | Thai:\n"
        "'Hobbies – PayPal to Fineco' -> 'Hobby – da PayPal a Fineco' | "
        "'งานอดิเรก – จาก PayPal ไป Fineco'\n"
        "'Work Salary – ACME SRL Mar Salary' -> 'Stipendio – ACME SRL stipendio di marzo' | "
        "'เงินเดือน – ACME SRL เงินเดือนเดือนมีนาคม'\n"
        "'lang' is the ISO 639-1 code of the original entry (not of the translation). "
        "Return one item per input, with the same i."
    )
    if glossary:
        system += "\nUse these category words of the app:\n" + "\n".join(glossary)
    user = json.dumps({"texts": [{"i": n, "text": t} for n, t in enumerate(texts)]},
                      ensure_ascii=False)
    answer = ask_json(system, user, TRANSLATE_SCHEMA,
                      max_tokens=max(3000, 250 * len(texts)), effort="low")
    out = [None] * len(texts)
    for item in answer.get("items", []):
        n = item.get("i")
        text = (item.get("text") or "").strip()
        if not (isinstance(n, int) and 0 <= n < len(texts) and text):
            continue
        if invented_name(texts[n], text):
            log.warning("AI changed a name: %r -> %r", texts[n], text)
            continue
        out[n] = (text[:1000], (item.get("lang") or "")[:8].lower())
    return out


def translate_app_texts(texts, target):
    """Texts of the app interface (may contain %(name)s placeholders)."""
    system = (
        f"You translate the interface of a personal finance web app from English into "
        f"{language_name(target)}. Short, natural, consistent; the app is used by a "
        "couple to track spending, accounts, investments and net worth.\n"
        "Keep placeholders like %(n)s or %% exactly, and any HTML tags.\n"
        "Return one item per input, with the same i; 'lang' is always \"en\"."
    )
    user = json.dumps({"texts": [{"i": n, "text": t} for n, t in enumerate(texts)]},
                      ensure_ascii=False)
    answer = ask_json(system, user, TRANSLATE_SCHEMA, max_tokens=max(2000, 150 * len(texts)))
    out = [None] * len(texts)
    for item in answer.get("items", []):
        n = item.get("i")
        if isinstance(n, int) and 0 <= n < len(texts) and item.get("text", "").strip():
            out[n] = item["text"].strip()
    return out


# -- Voice entry --------------------------------------------------------------------

def voice_schema():
    return {
        "type": "object",
        "properties": {"transactions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "amount": {"type": ["number", "null"]},
                "currency": {"type": ["string", "null"]},
                "direction": {"type": "string", "enum": ["out", "in"]},
                "description": {"type": "string"},
                "category_id": {"type": ["integer", "null"]},
                "account_id": {"type": ["integer", "null"]},
                "date": {"type": ["string", "null"]},
            },
            "required": ["amount", "currency", "direction", "description", "category_id",
                         "account_id", "date"],
            "additionalProperties": False}}},
        "required": ["transactions"],
        "additionalProperties": False,
    }


def understand(text, categories, accounts, currencies, today, language):
    """The movements in a spoken sentence (a list of dicts, see voice_schema)."""
    system = (
        "You read what a person said (or typed) to record money spent or received in a "
        "personal finance app, and extract EVERY movement in it.\n"
        f"Today is {today.isoformat()} ({today.strftime('%A')}). The person speaks "
        f"{language_name(language)}, but may mix Italian, English and Thai.\n"
        "Fields:\n"
        "- amount: positive number, null if not said.\n"
        f"- currency: one of {', '.join(currencies)}; null if not said.\n"
        "- direction: 'in' for money received (salary, refund, gift received), else 'out'.\n"
        "- description: short (max 50 characters), in the words the person used, "
        "without the amount and currency.\n"
        "- category_id: the id of the best category below, null if none fits.\n"
        "- account_id: only if the person names an account or bank below, else null.\n"
        "- date: YYYY-MM-DD if a day is said ('yesterday', 'ieri', 'เมื่อวาน', "
        "'last friday'), else null.\n"
        "Categories (id: name):\n" + "\n".join(categories) +
        "\nAccounts (id: name):\n" + ("\n".join(accounts) or "(none)")
    )
    answer = ask_json(system, text, voice_schema(), max_tokens=3000)
    return answer.get("transactions", [])
