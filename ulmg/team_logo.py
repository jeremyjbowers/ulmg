# ABOUTME: Checks and storage for a club's SVG logo.
# ABOUTME: The file goes to Spaces when credentials exist, and to local media otherwise.

import os
import tempfile

from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage

_MAX_BYTES = 512 * 1024


def validate_team_logo(upload):
    """An uploaded logo is an SVG, and it is small enough to serve on a page."""
    name = (getattr(upload, "name", "") or "").lower()
    if not name.endswith(".svg"):
        raise ValidationError("The logo has to be an SVG file.")
    raw = upload.read()
    if hasattr(upload, "seek"):
        upload.seek(0)
    if len(raw) > _MAX_BYTES:
        raise ValidationError("The logo SVG has to be under 512KB.")
    text = raw.decode("utf-8", errors="ignore").lower()
    if "<svg" not in text:
        raise ValidationError("The logo file is not an SVG.")


def logo_upload_to(instance, filename):
    """One file per club, named for the abbreviation."""
    abbr = (getattr(instance, "abbreviation", None) or "team").lower()
    return f"{abbr}.svg"


def team_logo_storage():
    """Spaces when the app has credentials. Local media for everyone else."""
    if os.getenv("AWS_ACCESS_KEY_ID") and os.getenv("AWS_SECRET_ACCESS_KEY"):
        from storages.backends.s3boto3 import S3Boto3Storage

        class TeamLogoStorage(S3Boto3Storage):
            # A class value wins over AWS_LOCATION, which is the static-file prefix.
            location = "team-logos"
            querystring_auth = False
            file_overwrite = True

        return TeamLogoStorage()
    root = os.path.join(tempfile.gettempdir(), "ulmg-team-logos")
    os.makedirs(root, exist_ok=True)
    return FileSystemStorage(location=root, base_url="/media/")
