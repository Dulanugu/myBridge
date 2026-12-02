"""Build the Caddy snippet that 404s every URL whose first segment Django does not route.

caddy/Caddyfile imports the file this module generates, caddy/allowed-paths.caddy. The
file is not checked in: `manage.py write_caddy_allowlist` writes it, and the justfile's
`_deploy` recipe runs that before building the Caddy image, so it always reflects the
routes being deployed.
"""

import re
from pathlib import Path

from django.conf import settings
from django.urls import URLPattern, URLResolver, get_resolver

ALLOWLIST_FILE = Path(__file__).resolve().parents[2] / "caddy" / "allowed-paths.caddy"

# Routes that exist in Django but that Caddy should not pass through. Development-only
# routes never sit behind Caddy, and Prometheus scrapes /metrics from Django directly,
# so nobody needs it through the public site.
DELIBERATELY_UNALLOWED = frozenset({"__reload__", ".well-known", "__debug__", "metrics"})


def _routes(patterns, prefix: str = ""):
    for p in patterns:
        route = prefix + str(p.pattern)
        if isinstance(p, URLResolver):
            yield from _routes(p.url_patterns, route)
        elif isinstance(p, URLPattern):
            yield route


def allowed_first_segments() -> list[str]:
    """Every first path segment that Django routes or serves, minus the unallowed ones.

    The empty route (the home page) is handled by the regex itself, not listed here.
    """
    segments = {settings.STATIC_URL.strip("/")}
    for route in _routes(get_resolver().url_patterns):
        # Some packages, such as the debug toolbar, register regex routes like "^__debug__/".
        segment = route.removeprefix("^").split("/")[0]
        if segment.startswith("<"):
            raise ValueError(
                f"route {route!r} starts with a variable, so no allowlist can cover it"
            )
        if segment and segment not in DELIBERATELY_UNALLOWED:
            segments.add(segment)
    return sorted(segments)


def caddy_snippet() -> str:
    alternatives = "|".join(re.escape(s) for s in allowed_first_segments())
    return f"""\
# This file is generated from Django's URL configuration on every deploy, and is not
# checked in. Do not edit it by hand.
#
# The matcher is true for a request whose path is NOT one of Django's first segments.
# caddy/Caddyfile imports it into the (junkpaths) snippet, which answers those with 404.
@unserved {{
    not path_regexp ^/($|({alternatives})(/|$))
}}
"""
