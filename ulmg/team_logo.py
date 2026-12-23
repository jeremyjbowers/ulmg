# ABOUTME: Checks and storage for a club's SVG logo, and the built-in lettering used until one is uploaded.
# ABOUTME: Uploads go to Spaces when credentials exist, local media otherwise; built-in art ships in ulmg/static/team-logos.

import os
import re
import tempfile
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage

_MAX_BYTES = 512 * 1024

# Felt-letter art for each league club, one file per abbreviation, served by this site.
BUILT_IN_DIR = Path(__file__).resolve().parent / "static" / "team-logos"
BUILT_IN_URL = "/team-logos/"
_BUILT_IN_NAME = re.compile(r"^[a-z]{3}$")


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


def _built_in_files():
    """The art on disk, by lowercase abbreviation. Paths come from the folder listing, never from a request."""
    if not BUILT_IN_DIR.is_dir():
        return {}
    return {path.stem: path for path in BUILT_IN_DIR.glob("*.svg") if _BUILT_IN_NAME.match(path.stem)}


def built_in_logo_path(abbreviation):
    """The club's built-in SVG on disk, or None when there is no art for it."""
    name = (abbreviation or "").strip().lower()
    return _built_in_files().get(name)


def built_in_logo_url(abbreviation):
    """Where the page loads the club's built-in logo, or an empty string."""
    path = built_in_logo_path(abbreviation)
    return f"{BUILT_IN_URL}{path.name}" if path else ""


def team_logo_url(team):
    """The uploaded logo when a club has one, then its built-in lettering, then nothing."""
    logo = getattr(team, "logo", None)
    if logo:
        return logo.url
    return built_in_logo_url(getattr(team, "abbreviation", ""))
