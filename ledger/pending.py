"""Keep an uploaded statement for a few minutes between two form submissions.

Used when the PDF password is missing/wrong or the account must be chosen:
the user fixes that and presses the button again without re-selecting the
file. Files live in MEDIA_ROOT/pending, are tied to the user's session and are
deleted after use or after PENDING_MAX_AGE.
"""

import time
import uuid
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile

PENDING_MAX_AGE = 60 * 60    # one hour
SESSION_KEY = "pending_upload"


def _dir():
    path = Path(settings.MEDIA_ROOT) / "pending"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cleanup():
    cutoff = time.time() - PENDING_MAX_AGE
    for f in _dir().glob("*.bin"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)


def keep(request, upload, key=SESSION_KEY):
    """Store the upload; returns its original name for the page. `key`: the
    session slot (the bank emails file has its own)."""
    _cleanup()
    discard(request, key)
    token = uuid.uuid4().hex
    upload.seek(0)
    (_dir() / f"{token}.bin").write_bytes(upload.read())
    upload.seek(0)
    request.session[key] = {"token": token, "name": upload.name}
    return upload.name


def current(request, key=SESSION_KEY):
    """Name of the kept file, or None."""
    info = request.session.get(key)
    if info and (_dir() / f"{info['token']}.bin").exists():
        return info["name"]
    return None


def load(request, key=SESSION_KEY):
    info = request.session.get(key)
    if not info:
        return None
    path = _dir() / f"{info['token']}.bin"
    if not path.exists():
        return None
    return SimpleUploadedFile(info["name"], path.read_bytes())


def discard(request, key=SESSION_KEY):
    info = request.session.pop(key, None)
    if info:
        (_dir() / f"{info['token']}.bin").unlink(missing_ok=True)
