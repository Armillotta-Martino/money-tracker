"""Opening PDF statements, with an optional password.

The password is only used to open the file in memory; it is never stored.
"""

from contextlib import contextmanager

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect

from .base import ParseError, PasswordRequired


def _is_password_error(exc):
    # pdfplumber wraps pdfminer's error in its own PdfminerException.
    while exc is not None:
        if isinstance(exc, PDFPasswordIncorrect) or any(
                isinstance(a, PDFPasswordIncorrect) for a in getattr(exc, "args", ())):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


@contextmanager
def open_pdf(fileobj, password=None):
    try:
        pdf = pdfplumber.open(fileobj, password=password or "")
        pdf.pages  # noqa: B018  (forces decryption, so a wrong password fails here)
    except Exception as e:  # noqa: BLE001  (wrong password, not a PDF, damaged file…)
        if _is_password_error(e):
            if password:
                raise PasswordRequired("Wrong password for this PDF.") from None
            raise PasswordRequired("This PDF is protected: enter its password.") from None
        raise ParseError(f"Cannot read the PDF: {e}") from e
    try:
        yield pdf
    finally:
        pdf.close()
