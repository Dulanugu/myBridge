"""The Web App Manifest and the Service Worker: what makes the site installable.

Both are served from the site root (not from STATIC_URL), so these tests care about
where they live and what headers they carry -- a worker served from the wrong path
would silently control nothing.
"""

import json

import pytest
from django.contrib.staticfiles import finders
from django.test import Client


def test_manifest_is_served_from_the_root(db: None) -> None:
    response = Client().get("/manifest.webmanifest")

    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("application/manifest+json")
    # A stale manifest would keep showing the old icon after a rename.
    assert "no-cache" in response.headers["Cache-Control"]


def test_manifest_can_claim_the_whole_site(db: None) -> None:
    body = json.loads(Client().get("/manifest.webmanifest").content)

    # Both are needed for "Add to Home screen" to open the site rather than a subpath.
    assert body["start_url"] == "/"
    assert body["scope"] == "/"
    # Without standalone the installed icon opens inside browser chrome.
    assert body["display"] == "standalone"


@pytest.mark.parametrize("purpose", ["any", "maskable"])
def test_manifest_icons_exist_on_disk(purpose: str, db: None) -> None:
    """A manifest naming a missing icon makes Chrome refuse to install the app."""
    body = json.loads(Client().get("/manifest.webmanifest").content)

    icons = [i for i in body["icons"] if i["purpose"] == purpose]
    assert icons, f"no {purpose} icon in the manifest"
    for icon in icons:
        assert icon["src"].startswith("/static/"), icon
        found = finders.find(icon["src"].removeprefix("/static/"))
        assert found, f"{icon['src']} is listed in the manifest but not in static files"

def test_service_worker_is_served_from_the_root(db: None) -> None:
    response = Client().get("/sw.js")

    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/javascript")
    # Without this a worker that ever moves under a subdirectory silently loses the
    # ability to control "/", which would take the whole PWA down without an error.
    assert response.headers["Service-Worker-Allowed"] == "/"
    assert "no-cache" in response.headers["Cache-Control"]
    assert b"addEventListener(\"fetch\"" in response.content


def test_service_worker_leaves_pages_to_the_network(db: None) -> None:
    """The worker must not cache pages or endpoints -- see the comment at the top of sw.js."""
    body = Client().get("/sw.js").content.decode()

    assert 'url.pathname.startsWith("/static/")' in body
    assert 'request.method !== "GET"' in body
def test_every_page_advertises_the_manifest_and_installs_the_worker(db: None) -> None:
    body = Client().get("/").content.decode()

    assert 'rel="manifest"' in body
    assert "/manifest.webmanifest" in body
    assert 'rel="apple-touch-icon"' in body
    # Without this registration nothing is ever cached and the app is not installable.
    assert "serviceWorker.register('/sw.js'" in body