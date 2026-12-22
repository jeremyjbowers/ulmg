# ABOUTME: Serves the service worker and the clubs' built-in logos from this site.
# ABOUTME: A service worker has to come from this origin; logos come from here so they work before any collectstatic.

from pathlib import Path

from django.http import Http404, HttpResponse

from ulmg.team_logo import built_in_logo_path

STATIC = Path(__file__).resolve().parents[1] / "static"

ASSETS = {
    "service_worker": (STATIC / "sw.js", "no-cache"),
}


def _asset(request, key):
    path, cache_control = ASSETS[key]
    if not path.is_file():
        raise Http404(key)
    response = HttpResponse(path.read_bytes(), content_type="text/javascript; charset=utf-8")
    response["Cache-Control"] = cache_control
    return response


def service_worker(request):
    response = _asset(request, "service_worker")
    response["Service-Worker-Allowed"] = "/"
    return response


def team_logo(request, name):
    """A club's built-in SVG logo, by its lowercase abbreviation."""
    path = built_in_logo_path(name) if name == name.lower() else None
    if path is None:
        raise Http404(name)
    response = HttpResponse(path.read_bytes(), content_type="image/svg+xml")
    response["Cache-Control"] = "public, max-age=86400"
    return response
