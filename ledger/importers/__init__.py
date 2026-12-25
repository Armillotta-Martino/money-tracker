"""Bank statement parsers.

Each parser turns a file into a ParsedStatement:  parser(fileobj, password=None).
The import page detects the format, reconciles the statement, matches it
against existing transactions and lets the user confirm.

To add a bank: write a parser, register it in PARSERS / PARSER_LABELS and
teach detect_format() to recognise it.
"""

import openpyxl

from . import fineco, fineco_xlsx, hype, hype_pdf, thai_pdf, thai_xlsx, trade_republic
from .base import ParsedLine, ParsedStatement, ParseError, PasswordRequired  # noqa: F401
from .pdf import open_pdf

PARSERS = {
    "fineco_pdf": fineco.parse_pdf,
    "fineco_xlsx": fineco_xlsx.parse_xlsx,
    "hype_xlsx": hype.parse_xlsx,
    "hype_csv": hype.parse_csv,
    "hype_pdf": hype_pdf.parse_pdf,
    "trade_republic_csv": trade_republic.parse_csv,
    "bbl_pdf": thai_pdf.parse_bbl_pdf,
    "kbank_pdf": thai_pdf.parse_kbank_pdf,
    "krungsri_pdf": thai_pdf.parse_krungsri_pdf,
    "scb_pdf": thai_pdf.parse_scb_pdf,
    "bbl_xlsx": thai_xlsx.parse_bbl_xlsx,
    "kbank_xlsx": thai_xlsx.parse_kbank_xlsx,
}

PARSER_LABELS = {
    "fineco_pdf": "Fineco – Estratto conto (PDF)",
    "fineco_xlsx": "Fineco – Movimenti (Excel)",
    "hype_xlsx": "Hype – Lista movimenti (Excel)",
    "hype_csv": "Hype – Lista movimenti (CSV)",
    "hype_pdf": "Hype – Estratto conto (PDF)",
    "trade_republic_csv": "Trade Republic – Transaction export (CSV)",
    "bbl_pdf": "Bangkok Bank – statement (PDF)",
    "kbank_pdf": "KBank – statement (PDF)",
    "krungsri_pdf": "Krungsri – statement (PDF)",
    "scb_pdf": "SCB – statement (PDF)",
    "bbl_xlsx": "Bangkok Bank – statement converted to Excel",
    "kbank_xlsx": "KBank – statement converted to Excel",
}

AUTO = "auto"
PARSER_CHOICES = [(AUTO, "Automatic")] + list(PARSER_LABELS.items())


def _is_pdf(fileobj):
    fileobj.seek(0)
    head = fileobj.read(5)
    fileobj.seek(0)
    return head == b"%PDF-"


def detect_format(fileobj, password=None):
    """Recognise the bank and file type from the content (not the file name).

    Raises PasswordRequired for a protected PDF without the right password,
    ParseError when the format is unknown."""
    if _is_pdf(fileobj):
        with open_pdf(fileobj, password) as pdf:
            text = pdf.pages[0].extract_text() or ""
        fileobj.seek(0)
        if "ESTRATTO CONTO HYPE" in text:
            return "hype_pdf"
        if "FinecoBank" in text or "FEBIITM" in text:
            return "fineco_pdf"
        # Thai statements name the other banks in their descriptions: the
        # issuing bank's own name first.
        if "Bank of Ayudhya" in text:
            return "krungsri_pdf"
        if "SIAM COMMERCIAL BANK" in text.upper():
            return "scb_pdf"
        if "Bangkok Bank" in text:
            return "bbl_pdf"
        if "K PLUS" in text or "Kasikorn" in text or "KBank" in text:
            return "kbank_pdf"
        raise ParseError("Unknown PDF statement: choose the format by hand.")

    fileobj.seek(0)
    head = fileobj.read(4096)
    fileobj.seek(0)
    if isinstance(head, bytes) and not head.startswith((b"PK", b"\xd0\xcf")):  # not Excel
        text = head.decode("utf-8", errors="ignore").lower()
        if "data operazione" in text and "data contabile" in text:
            return "hype_csv"
        if trade_republic.looks_like(text):
            return "trade_republic_csv"
        raise ParseError("Unknown CSV or text file: choose the format by hand.")

    try:
        wb = openpyxl.load_workbook(fileobj, read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise ParseError("The file is neither a PDF nor an Excel file.") from e
    finally:
        fileobj.seek(0)
    text = " ".join(str(c).lower() for ws in wb.worksheets
                    for row in ws.iter_rows(max_row=40, values_only=True)
                    for c in row if c is not None)
    if fineco_xlsx.looks_like(text):
        return "fineco_xlsx"
    if "data operazione" in text and "data contabile" in text:
        return "hype_xlsx"
    if "particulars" in text:
        return "bbl_xlsx"
    if "descriptions" in text and "outstanding balance" in text:
        return "kbank_xlsx"
    raise ParseError("Unknown Excel statement: choose the format by hand.")
