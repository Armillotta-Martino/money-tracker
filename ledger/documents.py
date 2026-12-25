"""Bank documents kept for reference (Review page): statements and movements
lists as the bank gave them. The type and the period are guessed from the
file name, e.g. "2019 Q1.pdf", "Estratto conto 2023.pdf",
"Lista movimenti 01 Gen 2018 - 31 Dic 2018.xlsx"."""

import calendar
import hashlib
import re
from datetime import date
from pathlib import Path

from .models import BankDocument

EXTENSIONS = {".pdf", ".csv", ".xlsx", ".xls", ".ofx", ".qif", ".txt", ".png", ".jpg", ".jpeg"}
MAX_BYTES = 20 * 1024 * 1024
TABLES = {".csv", ".xlsx", ".xls", ".ofx", ".qif"}

MONTHS = {
    # Italian and English: the first three letters are enough
    "gen": 1, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "may": 5, "giu": 6, "jun": 6,
    "lug": 7, "jul": 7, "ago": 8, "aug": 8, "set": 9, "sep": 9, "ott": 10, "oct": 10,
    "nov": 11, "dic": 12, "dec": 12,
}
_DAY = r"(\d{1,2})\s+([a-zA-Z]{3,})\.?\s+(\d{4})"
_RANGE = re.compile(_DAY + r"\s*[-–]\s*" + _DAY)
_QUARTER = re.compile(r"\b(20\d{2})\s*[-_ ]?\s*Q([1-4])\b", re.I)
_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")
# Thai banks: "STM_SA0001_01DEC25_31MAY26", "AcctSt_Jan26"
_COMPACT = re.compile(r"(\d{2})([A-Za-z]{3})(\d{2})_(\d{2})([A-Za-z]{3})(\d{2})(?!\d)")
_MONTH_YEAR = re.compile(r"(?<![A-Za-z])([A-Za-z]{3})(\d{2})(?!\d)")


def _day(d, mon, y):
    m = MONTHS.get(mon[:3].lower())
    if not m:
        return None
    try:
        return date(int(y), m, int(d))
    except ValueError:
        return None


def guess(filename):
    """(kind, period_start, period_end) from the file name; dates may be None."""
    name = Path(filename).stem
    ext = Path(filename).suffix.lower()
    kind = BankDocument.MOVEMENTS if ext in TABLES else (
        BankDocument.STATEMENT if ext == ".pdf" else BankDocument.OTHER)
    m = _RANGE.search(name)
    if m:
        start, end = _day(*m.group(1, 2, 3)), _day(*m.group(4, 5, 6))
        if start and end and start <= end:
            return kind, start, end
    m = _COMPACT.search(name)
    if m:
        start = _day(m.group(1), m.group(2), "20" + m.group(3))
        end = _day(m.group(4), m.group(5), "20" + m.group(6))
        if start and end and start <= end:
            return kind, start, end
    m = _MONTH_YEAR.search(name)
    if m and MONTHS.get(m.group(1).lower()):
        y, mo = 2000 + int(m.group(2)), MONTHS[m.group(1).lower()]
        return kind, date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1])
    m = _QUARTER.search(name)
    if m:
        y, q = int(m.group(1)), int(m.group(2))
        last = q * 3
        return kind, date(y, last - 2, 1), date(y, last, calendar.monthrange(y, last)[1])
    years = sorted({int(y) for y in _YEAR.findall(name)})
    if len(years) == 1:
        return kind, date(years[0], 1, 1), date(years[0], 12, 31)
    return kind, None, None


class Refused(Exception):
    pass


def store(account, upload, user, kind=""):
    """Save one uploaded file. Returns (document, created). The same file
    for the same account is kept once."""
    ext = Path(upload.name).suffix.lower()
    if ext not in EXTENSIONS:
        raise Refused("type")
    if upload.size > MAX_BYTES:
        raise Refused("size")
    sha = hashlib.sha256()
    for chunk in upload.chunks():
        sha.update(chunk)
    digest = sha.hexdigest()
    same = BankDocument.objects.filter(account=account, sha256=digest).first()
    if same:
        return same, False
    guessed, start, end = guess(upload.name)
    upload.seek(0)
    doc = BankDocument(account=account, kind=kind or guessed, filename=Path(upload.name).name[:255],
                       size=upload.size, sha256=digest, period_start=start, period_end=end,
                       uploaded_by=user)
    doc.file.save(Path(upload.name).name, upload, save=False)
    doc.save()
    return doc, True


def delete(doc):
    doc.file.delete(save=False)
    doc.delete()
