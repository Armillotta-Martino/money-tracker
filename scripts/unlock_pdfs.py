"""Save copies without the password of protected PDF statements.

    .venv/Scripts/python scripts/unlock_pdfs.py "C:/Users/.../Bank documents"

Looks in the folder and its subfolders for PDFs that need a password and have
no "<name>_unlocked.pdf" next to them yet. Asks for the password once (it is
not shown on screen and not saved anywhere) and tries it on each file. The
originals are not changed. Files the password does not open are listed.
"""

import getpass
import sys
from pathlib import Path

from pypdf import PdfReader, PdfWriter


def main(folder):
    root = Path(folder)
    todo = []
    for path in sorted(root.rglob("*.pdf")):
        if path.stem.endswith("_unlocked") or path.with_name(f"{path.stem}_unlocked.pdf").exists():
            continue
        if PdfReader(str(path)).is_encrypted:
            todo.append(path)
    if not todo:
        print("No locked PDF without an unlocked copy.")
        return
    print(f"{len(todo)} locked PDF(s):")
    for p in todo:
        print("  ", p.relative_to(root))
    password = getpass.getpass("Password (not shown, not saved): ")
    failed = []
    for path in todo:
        reader = PdfReader(str(path))
        if not reader.decrypt(password):
            failed.append(path)
            continue
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        target = path.with_name(f"{path.stem}_unlocked.pdf")
        with open(target, "wb") as fh:
            writer.write(fh)
        print("  saved", target.relative_to(root))
    for path in failed:
        print("  wrong password for", path.relative_to(root))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
