"""The plumbing that lets a phone install this site as an app.

`/manifest.webmanifest` is served from the site root rather than from `STATIC_URL`
because `start_url` has to sit inside `scope`, and `scope` is resolved against the
manifest's own URL -- a manifest under `/static/` cannot claim `/` without extra
ceremony.
"""

import json
from pathlib import Path

from django.contrib.staticfiles import finders
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound
from django.templatetags.static import static

# Matches --green in app/static/app/bridge.css, which is the colour of the icons.
THEME_COLOR = "#1d8a4e"


def _manifest() -> dict[str, object]:
    return {
        "name": "桥牌俱乐部",
        "short_name": "桥牌",
        "description": "内部桥牌平台：大厅、私人房间、复式比赛、教学与复盘。",
        "lang": "zh-CN",
        "start_url": "/",
        "scope": "/",
        # standalone: no address bar, but the OS status bar still shows the time.
        "display": "standalone",
        "orientation": "any",
        "background_color": "#f5f5f7",
        "theme_color": THEME_COLOR,
        "icons": [
            {
                "src": static("app/icons/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": static("app/icons/icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                # Android crops maskable icons to whatever shape the launcher likes; this
                # copy keeps the glyph inside the inner 80% so the spade never gets cut.
                "src": static("app/icons/icon-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }


def manifest_view(request: HttpRequest) -> HttpResponse:
    # no-cache: a new icon or name should land on the next launch, not in a week.
    return HttpResponse(
        json.dumps(_manifest(), ensure_ascii=False, indent=2),
        content_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )
def service_worker_view(request: HttpRequest) -> HttpResponse:
    found = finders.find("app/sw.js")
    if found is None:
        return HttpResponseNotFound("sw.js is missing from the static files")

    return HttpResponse(
        Path(found).read_bytes(),
        content_type="text/javascript",
        headers={
            # The worker already lives at the root, but if it ever moves under a
            # subdirectory this header keeps its scope at "/" instead of silently
            # shrinking it to that directory.
            "Service-Worker-Allowed": "/",
            # The browser re-checks the worker on every load. Letting a proxy hold it
            # for an hour would strand people on an old caching strategy.
            "Cache-Control": "no-cache",
        },
    )