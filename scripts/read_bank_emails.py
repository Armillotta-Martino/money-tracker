"""Bank notification emails -> a small file for the Import page.

Thai bank statements say only "PMT. PROMPTPAY mPhone" for most payments; the
email the bank sends for each one says who was paid and at what time. This
reads a Gmail export (Google Takeout, a .mbox file), keeps only the payment
emails of Bangkok Bank and KBank (K PLUS) and writes them to a small JSON
file next to the mailbox: bank, account (as the email masks it), day, time,
amount, payee. Upload
that file on the Import page ("Bank emails"); the rest of the mail never
leaves this computer.

    python scripts/read_bank_emails.py "C:/.../Takeout/Mail/All mail.mbox"
    python scripts/read_bank_emails.py mail.mbox bank_emails.json

Only reads the mailbox.
"""
import html
import json
import mailbox
import re
import sys
from collections import Counter
from decimal import Decimal
from email.header import decode_header, make_header
from pathlib import Path

TH_MONTHS = {m: i + 1 for i, m in enumerate(
    "มกราคม กุมภาพันธ์ มีนาคม เมษายน พฤษภาคม มิถุนายน กรกฎาคม สิงหาคม กันยายน ตุลาคม "
    "พฤศจิกายน ธันวาคม".split())}
FORMAT = "ledger-bank-emails"


def _header(value):
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def lines_of(msg):
    """The email's text, one stripped line per element (HTML made text)."""
    for part in msg.walk():
        kind = part.get_content_type()
        if kind in ("text/plain", "text/html") and not part.is_multipart():
            raw = part.get_payload(decode=True) or b""
            text = raw.decode(part.get_content_charset() or "utf-8", "replace")
            if kind == "text/html":
                text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
                text = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|td|li|h\d)>", "\n", text)
                text = html.unescape(re.sub(r"<[^>]+>", " ", text))
            text = re.sub(r"[ \t\xa0]+", " ", text)
            return [l.strip() for l in text.splitlines() if l.strip()]
    return []


def _after(lines, label):
    """Bangkok Bank: the value is on the line after its label."""
    for i, line in enumerate(lines[:-1]):
        if line.rstrip(" :") == label:
            return lines[i + 1]
    return ""


def _field(lines, label):
    """KBank and the Bangkok Bank alerts: "label: value" on one line."""
    for line in lines:
        if line.startswith(label):
            return line[len(label):].strip(" :")
    return ""


def _money(text):
    text = re.sub(r"[^\d.]", "", text or "")
    return str(Decimal(text)) if text else None


def _thai_date(text):
    """'25 ตุลาคม 2569 เวลา 07:53:15 น.' -> ('2026-10-25', '07:53:15')."""
    m = re.search(r"(\d{1,2}) (\S+) (\d{4}) เวลา (\d{1,2}:\d{2}(?::\d{2})?)", text or "")
    if not m or m.group(2) not in TH_MONTHS:
        return None, None
    return f"{int(m.group(3)) - 543:04d}-{TH_MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}", m.group(4)


def bangkok_bank(subject, lines):
    first = " ".join(lines[:2])
    if "Payments confirmation" in subject or "จ่ายด้วยคิวอาร์" in subject + first:
        kind, payee = "payment", _after(lines, "ชื่อบริษัท / ชื่อผู้ให้บริการ")
        account = _after(lines, "เลขที่บัญชี / หมายเลขบัตรเครดิต") or _after(lines, "เลขที่บัญชี")
    elif "Funds transfer confirmation" in subject or "Confirmation of funds transfer" in subject:
        kind, payee = "transfer", _after(lines, "ชื่อบัญชี")
        account = _after(lines, "เลขที่บัญชี")
    elif "PromptPay Top Up" in subject:
        kind = "top-up"
        payee = " – ".join(filter(None, [_after(lines, "ชื่อผู้ให้บริการ"),
                                         _after(lines, "ชื่อเจ้าของ e-wallet")]))
        account = _after(lines, "เลขที่บัญชี")
    elif "Cardless" in subject:
        kind, payee = "atm", "ATM " + _after(lines, "ถอนเงินที่")
        account = _after(lines, "เลขที่บัญชี")
    elif "บริจาค" in subject:
        kind, payee = "donation", _after(lines, "ชื่อบริษัท / ชื่อผู้ให้บริการ") or "Donation"
        account = _after(lines, "เลขที่บัญชี")
    elif "Withdraw/Transfer/Payment Notification" in subject or "เข้าบัญชี" in subject:
        # Alerts: amount and time, no name. Kept for the time of day.
        incoming = "เข้าบัญชี" in subject
        account = (_field(lines, "เงินเข้าบัญชีจากพร้อมเพย์") or _field(lines, "ฝาก/โอนเงินเข้าบัญชีผ่านระบบอัตโนมัติ")
                   or _field(lines, "ฝาก/โอนเงินเข้าบัญชี") or _field(lines, "ถอน/โอน/จ่ายเงิน จากบัญชี"))
        day, at = _thai_date(_field(lines, "รายการ ณ วันที่"))
        amount = _money(_field(lines, "ยอดเงิน (บาท)"))
        return {"bank": "bbl", "kind": "alert", "account": account, "date": day, "time": at,
                "amount": amount if incoming or not amount else "-" + amount, "payee": ""}
    else:
        return None
    day = at = None
    if "วันที่" in lines:
        i = lines.index("วันที่")
        day, at = _thai_date(" ".join(lines[i + 1:i + 3]))
    if not day:
        m = re.search(r"\((\d{2})/(\d{2})/(\d{4}) @ (\d{2}:\d{2}:\d{2})\)", subject)
        if m:
            day, at = f"{m.group(3)}-{m.group(2)}-{m.group(1)}", m.group(4)
    amount = _money(_after(lines, "จำนวนเงิน (บาท)"))
    return {"bank": "bbl", "kind": kind, "account": account, "date": day, "time": at,
            "amount": "-" + amount if amount else None, "payee": payee}


def kbank(subject, lines):
    if not subject.startswith("Result of") or "(Success)" not in subject:
        return None
    m = re.search(r"(\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})", _field(lines, "วันที่ทำรายการ"))
    if not m:
        return None
    payee = (_field(lines, "ชื่อบัญชี") or _field(lines, "ชื่อผู้รับเงิน")
             or _field(lines, "เพื่อเข้าบัญชีบริษัท") or _field(lines, "เพื่อเข้าบัญชีร้านค้า/บริษัท")
             or _field(lines, "ชื่อผู้ให้บริการ"))
    amount = _money(_field(lines, "จำนวนเงิน (บาท)"))
    return {"bank": "kbank", "kind": re.sub(r"Result of | \(Success\)", "", subject).lower(),
            "account": (_field(lines, "โอนเงินจากบัญชี") or _field(lines, "ชำระเงินจากบัญชี")
                        or _field(lines, "เติมเงินจากบัญชี")),
            "date": f"{m.group(3)}-{m.group(2)}-{m.group(1)}", "time": m.group(4),
            "amount": "-" + amount if amount else None, "payee": payee}


def read(path):
    """The payment emails of the mailbox, oldest first."""
    found = []
    for msg in mailbox.mbox(path):
        sender = _header(msg["from"]).lower()
        if "bangkokbank.com" in sender:
            reader = bangkok_bank
        elif "kasikornbank.com" in sender:
            reader = kbank
        else:
            continue
        rec = reader(_header(msg["subject"]).replace("\n", " "), lines_of(msg))
        if rec and rec["date"] and rec["amount"] and rec["account"]:
            found.append(rec)
    return sorted(found, key=lambda r: (r["date"], r["time"] or ""))


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    # By default next to the mailbox, not in the app's folder (deploy.sh
    # leaves bank_emails*.json out anyway).
    out = Path(argv[2]) if len(argv) > 2 else Path(argv[1]).with_name("bank_emails.json")
    found = read(argv[1])
    out.write_text(json.dumps({"format": FORMAT, "version": 1, "movements": found},
                              ensure_ascii=False), encoding="utf-8")
    counts = Counter((r["bank"], r["account"]) for r in found)
    print(f"{len(found)} payment emails written to {out.resolve()} ({out.stat().st_size // 1024} KB)")
    for (bank, account), n in counts.most_common():
        print(f"  {bank} {account}: {n}")
    print("Upload it on the Import page, under Bank emails.")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv))
