"""Load a folder of bank documents in one go: one subfolder per account,
named like the account (e.g. "Bank documents/Fineco/2019 Q1.pdf"). Files in
deeper folders count too ("SCB/2026/AcctSt_Jan26.pdf"). A few usual bank
names find their account by themselves ("Kasikorn Bank" -> KBank); others
with --map "Folder=Account". When a locked PDF has an unlocked copy next to
it ("x_unlocked.pdf", see scripts/unlock_pdfs.py), only the copy is kept, so
it can be checked without the password. Files already there are skipped, so
it can be run again."""

from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError

from ledger import documents
from ledger.models import Account

# Folder name (lower case) -> account name, for banks known by two names.
ALIASES = {"kasikorn bank": "KBank", "kasikorn": "KBank", "kbank": "KBank",
           "krungsri bank": "Krungsri", "bank of ayudhya": "Krungsri",
           "siam commercial bank": "SCB", "scb": "SCB", "bangkok bank": "Bangkok Bank",
           "bbl": "Bangkok Bank"}


def find_account(folder_name, mapping):
    name = mapping.get(folder_name.lower()) or folder_name
    account = Account.objects.filter(name__iexact=name).first()
    if account is None and folder_name.lower() in ALIASES:
        account = Account.objects.filter(name__iexact=ALIASES[folder_name.lower()]).first()
    return account


def files_to_keep(folder):
    """Every file in the folder and below; a locked original is left out when
    its unlocked copy is there."""
    paths = sorted(p for p in folder.rglob("*") if p.is_file())
    names = {p for p in paths}
    keep = []
    for p in paths:
        if p.suffix.lower() == ".pdf" and not p.stem.endswith("_unlocked") \
                and p.with_name(f"{p.stem}_unlocked.pdf") in names:
            continue
        keep.append(p)
    return keep


class Command(BaseCommand):
    help = "Keep the files of FOLDER/<account name>/ as bank documents of that account."

    def add_arguments(self, parser):
        parser.add_argument("folder")
        parser.add_argument("--map", action="append", default=[],
                            help='"Folder name=Account name", when they differ')

    def handle(self, folder, **options):
        root = Path(folder)
        if not root.is_dir():
            raise CommandError(f"Not a folder: {root}")
        mapping = {}
        for item in options["map"]:
            if "=" not in item:
                raise CommandError(f'Use --map "Folder=Account", not {item!r}')
            left, right = item.split("=", 1)
            mapping[left.strip().lower()] = right.strip()
        for sub in sorted(p for p in root.iterdir() if p.is_dir()):
            account = find_account(sub.name, mapping)
            if account is None:
                self.stdout.write(self.style.WARNING(f"{sub.name}: no account with this name, skipped."))
                continue
            added = same = refused = 0
            for f in files_to_keep(sub):
                upload = SimpleUploadedFile(f.name, f.read_bytes())
                try:
                    _doc, created = documents.store(account, upload, account.owner)
                except documents.Refused:
                    refused += 1
                    continue
                added += created
                same += not created
            self.stdout.write(f"{sub.name} -> {account.name}: {added} added, {same} already there, "
                              f"{refused} refused.")
