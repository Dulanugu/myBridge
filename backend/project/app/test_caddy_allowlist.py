"""Check the Caddy allowlist that `caddy_snippet()` builds from Django's URL configuration.

Caddy answers an empty 404 for any path whose first segment the snippet does not list,
so a mistake here makes a working page unreachable in production.
"""

import re

from app.caddy_allowlist import caddy_snippet


def allowlist() -> re.Pattern[str]:
    match = re.search(r"not path_regexp (\S+)", caddy_snippet())
    assert match, "caddy_snippet() no longer has the shape this test expects"
    return re.compile(match.group(1))


def test_caddy_allows_what_django_serves() -> None:
    rx = allowlist()
    for path in [
        "/",
        "/robots.txt",
        "/manifest.webmanifest",
        "/sw.js",
        "/hand/12/",
        "/tournaments.rss/",
        "/static/app/x.js",
        "/admin/",
    ]:
        assert rx.match(path), path


def test_caddy_refuses_what_scanners_ask_for() -> None:
    rx = allowlist()
    for path in ["/.npmrc", "/db.sql", "/wp-login", "/metrics", "/hand-x/1/", "/api/settings"]:
        assert not rx.match(path), path
