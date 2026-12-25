"""Understand a short spoken (or typed) sentence for the quick-add form.

    "caffè 2 euro"            -> 2.00 EUR, "caffè", Out › Bar
    "กาแฟ 50 บาท"              -> 50.00 THB, "กาแฟ", Out › Bar
    "spesa al 7-eleven 230 baht" -> 230.00 THB, Food › Groceries
    "stipendio 1500"          -> income 1500, Work › Salary

Only fills the form: the user checks it and taps Save.

With an AI set in .env (ledger/ai.py) the sentence is read by the AI, which
also understands several movements at once ("coffee 2 euro and lunch 12"),
dates ("yesterday") and account names; the rules below are the fallback
(`ai_failed` in the answer tells the page to say so: one movement only).

Category, in this order:
1. what the user chose last time for the same description;
2. a keyword in Italian, English or Thai (KEYWORDS);
3. a word that is the name of a category in any language.
"""

import logging
import re
from datetime import date as Date, timedelta
from decimal import Decimal, InvalidOperation

from .models import Category, Transaction

log = logging.getLogger(__name__)

THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")

CURRENCY_WORDS = {
    "EUR": ["euro", "euros", "eur", "€", "ยูโร"],
    "THB": ["baht", "bath", "bat", "thb", "฿", "บาท"],
    "USD": ["dollar", "dollars", "dollaro", "dollari", "usd", "$", "ดอลลาร์"],
}

INCOME_WORDS = ["stipendio", "ricevuto", "ricevuti", "entrata", "incasso", "rimborso",
                "received", "income", "salary", "refund", "paid me",
                "ได้รับ", "รายรับ", "เงินเดือน", "รับเงิน", "คืนเงิน"]

# Secondary category (English name, its primary) -> keywords in it / en / th.
KEYWORDS = {
    ("Bar", "Out"): ["caffè", "caffe", "coffee", "cappuccino", "birra", "beer", "bar",
                     "กาแฟ", "เบียร์"],
    ("Restaurants", "Food"): ["ristorante", "pizza", "pranzo", "cena", "restaurant", "lunch",
                              "dinner", "ร้านอาหาร", "อาหาร", "ข้าว", "ก๋วยเตี๋ยว"],
    ("Fast food", "Food"): ["mcdonald", "kfc", "burger", "fast food"],
    ("Groceries", "Food"): ["spesa", "supermercato", "grocery", "groceries", "7-eleven",
                            "seven", "makro", "lotus", "big c", "tops", "ซูเปอร์", "เซเว่น"],
    ("Gas", "Transportation"): ["benzina", "carburante", "fuel", "petrol", "gasoline",
                                "น้ำมัน"],
    ("Public transportation", "Transportation"): ["bus", "treno", "train", "taxi", "grab",
                                                  "bolt", "metro", "bts", "mrt", "แท็กซี่",
                                                  "รถไฟ", "รถเมล์"],
    ("Pharmacy", "Medical/Healthcare"): ["farmacia", "pharmacy", "medicine", "medicina",
                                         "ร้านยา", "ยา"],
    ("Doctor", "Medical/Healthcare"): ["medico", "dottore", "doctor", "hospital", "ospedale",
                                       "หมอ", "โรงพยาบาล"],
    ("SIM", "Personal"): ["ricarica", "sim", "ซิม", "เติมเงิน"],
    ("Barber", "Personal"): ["barbiere", "parrucchiere", "haircut", "barber", "ตัดผม"],
    ("Clothes", "Personal"): ["vestiti", "maglietta", "scarpe", "clothes", "shirt", "shoes",
                              "เสื้อ", "รองเท้า"],
    ("Rent", "House"): ["affitto", "rent", "ค่าเช่า"],
    ("Bill", "House"): ["bolletta", "luce", "acqua", "electricity", "water bill", "ค่าไฟ",
                        "ค่าน้ำ"],
    ("Internet", "House"): ["internet", "wifi", "wi-fi", "อินเทอร์เน็ต"],
    ("Pet", "House"): ["gatto", "cane", "veterinario", "cat", "dog", "vet", "แมว", "หมา",
                       "สัตว์เลี้ยง"],
    ("Salary", "Work"): ["stipendio", "salary", "เงินเดือน"],
}

NUMBER_RE = re.compile(r"(?<![\w.,])(\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?![\d])")
FILLER = {"per", "di", "da", "al", "alla", "allo", "il", "la", "lo", "un", "una", "for", "the",
          "a", "an", "at", "of", "ho", "speso", "pagato", "spent", "paid", "ค่า"}


def _amount(text):
    """The last number that is not part of a word like "7-eleven"."""
    found = [m for m in NUMBER_RE.finditer(text)
             if not re.match(r"-\w", text[m.end():m.end() + 2])
             and not re.search(r"\w-$", text[max(0, m.start() - 2):m.start()])]
    if not found:
        return None, text
    m = found[-1]
    raw = m.group(1)
    if re.fullmatch(r"\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?", raw):
        value = raw.replace(".", "").replace(" ", "").replace(",", ".")
    else:
        value = raw.replace(",", ".")
    try:
        amount = Decimal(value).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None, text
    return amount, (text[:m.start()] + " " + text[m.end():])


def _remove_word(text, word):
    if re.fullmatch(r"\w+", word):
        return re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", " ", text, flags=re.IGNORECASE)
    return re.sub(re.escape(word), " ", text, flags=re.IGNORECASE)


def _has(text, word):
    if re.fullmatch(r"[a-zà-ù]+", word):
        return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) is not None
    return word in text           # Thai has no spaces between words


def _from_history(user, description):
    from .suggest import category_for
    return category_for(user, description)


def _from_keywords(text):
    for (name, parent), words in KEYWORDS.items():
        if any(_has(text, w) for w in words):
            cat = Category.objects.filter(name_en=name, parent__name_en=parent).first()
            if cat:
                return cat
    return None


def _from_names(text):
    for cat in Category.objects.specific():
        for name in (cat.name_en, cat.name_it, cat.name_th):
            name = (name or "").lower()
            if len(name) >= 3 and _has(text, name):
                return cat
    return None


def parse(text, user):
    original = " ".join((text or "").split())
    work = original.lower().translate(THAI_DIGITS)
    amount, work = _amount(work)

    currency = None
    from .currencies import codes
    words_for = dict(CURRENCY_WORDS)
    for code in codes():                 # currencies added by the admin: "50 gbp"
        words_for.setdefault(code, [code.lower()])
    for code, words in words_for.items():
        for w in words:
            if _has(work, w):
                currency = currency or code
                work = _remove_word(work, w)

    direction = "in" if any(_has(original.lower(), w) for w in INCOME_WORDS) else "out"
    words = [w for w in work.split() if w not in FILLER]
    description = " ".join(words).strip(" ,.-")

    lowered = original.lower()
    category = (_from_history(user, description) or _from_keywords(lowered)
                or _from_names(lowered))
    return {
        "text": original,
        "amount": str(amount) if amount is not None else None,
        "currency": currency,
        "direction": direction,
        "description": description[:1].upper() + description[1:] if description else "",
        "category": ({"id": category.pk, "label": str(category),
                      "icon": category.display_icon} if category else None),
    }


# -- With the AI ----------------------------------------------------------------------

def _category_json(category):
    return ({"id": category.pk, "label": str(category), "icon": category.display_icon}
            if category else None)


def _ai_items(original, user):
    from django.utils import timezone

    from . import ai
    from .currencies import codes
    from .models import Account, Profile

    cats = list(Category.objects.specific())
    lines = [f"{c.pk}: {c.parent.name_en} › {c.name_en} ({c.name_it} / {c.name_th})"
             for c in cats]
    accounts = {a.pk: a for a in Account.objects.usable_by(user).filter(is_active=True)}
    known = list(codes())
    today = timezone.localdate()
    profile = Profile.objects.get(user=user)
    raw = ai.understand(original, lines, [f"{a.pk}: {a.name} ({a.currency})"
                                          for a in accounts.values()],
                        known, today, profile.language)
    by_id = {c.pk: c for c in cats}
    items = []
    for r in raw[:10]:
        try:
            amount = Decimal(str(r.get("amount"))).quantize(Decimal("0.01"))
            amount = abs(amount) if amount else None
        except (InvalidOperation, TypeError, ValueError):
            amount = None
        account = accounts.get(r.get("account_id"))
        currency = (r.get("currency") or "").upper()
        currency = currency if currency in known else (account.currency if account else None)
        description = " ".join(str(r.get("description") or "").split())[:100]
        category = _from_history(user, description) or by_id.get(r.get("category_id"))
        when = None
        try:
            when = Date.fromisoformat(r.get("date") or "")
            if not today - timedelta(days=400) <= when <= today:
                when = None
        except (TypeError, ValueError):
            pass
        items.append({
            "text": original,
            "amount": str(amount) if amount is not None else None,
            "currency": currency,
            "direction": "in" if r.get("direction") == "in" else "out",
            "description": description[:1].upper() + description[1:],
            "category": _category_json(category),
            "account": account.pk if account else None,
            "date": when.isoformat() if when else None,
        })
    return items


def understand(text, user):
    """{"items": [movements], "engine": "ai" | "rules"} for the quick-add form."""
    from . import ai
    original = " ".join((text or "").split())
    if ai.enabled() and original:
        try:
            items = _ai_items(original, user)
            if items:
                return {"items": items, "engine": "ai"}
        except ai.AIError as e:
            log.warning("AI voice entry failed, using the rules: %s", e)
            return {"items": [parse(original, user)], "engine": "rules", "ai_failed": True}
    return {"items": [parse(original, user)], "engine": "rules"}
