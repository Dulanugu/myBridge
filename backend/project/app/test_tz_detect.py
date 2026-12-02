"""Checks that `tz_detect`'s middleware activates a timezone whose offset is correct.

We used to ship our own copy of this middleware, because the version in `tz_detect`
activated a `pytz` zone, and `datetime.replace(tzinfo=<a pytz zone>)` -- which is what
Django's form cleaning does -- yields that zone's Local Mean Time offset rather than the
offset in effect.  For America/Los_Angeles that is -07:53 instead of -07:00, so every
datetime saved through a form, including ones the user never touched, moved by seven
minutes.  See https://github.com/adamcharnock/django-tz-detect/issues/80.

`tz_detect` 0.6.0 activates a `zoneinfo.ZoneInfo` instead, so our copy is gone and these
tests guard the library's behavior directly.
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.contrib.sessions.backends.base import SessionBase
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory
from django.utils import timezone
from tz_detect.middleware import TimezoneMiddleware


def request_with_detected_tz(tz_name: str) -> HttpRequest:
    request = RequestFactory().get("/")
    session = SessionBase()
    session["detected_tz"] = tz_name
    request.session = session
    return request


@pytest.fixture(autouse=True)
def _restore_timezone() -> Iterator[None]:
    yield
    timezone.deactivate()


def run_middleware(during_request: Callable[[], Any]) -> list[Any]:
    """Run the middleware over a request from America/Los_Angeles.

    Returns a list holding whatever `during_request` computed, which it computes while the
    detected timezone is active.
    """
    results = []

    def get_response(request: HttpRequest) -> HttpResponse:
        results.append(during_request())
        return HttpResponse()

    TimezoneMiddleware(get_response)(request_with_detected_tz("America/Los_Angeles"))

    return results


def test_middleware_activates_a_zoneinfo_zone() -> None:
    assert run_middleware(timezone.get_current_timezone) == [
        zoneinfo.ZoneInfo("America/Los_Angeles")
    ]


def test_replacing_tzinfo_with_the_active_zone_gives_the_real_offset() -> None:
    """This is the mangling from issue #80, in the smallest form we can write it.

    Django's form cleaning calls `datetime.replace(tzinfo=...)` with the active timezone.
    A `pytz` zone answers that with its Local Mean Time offset, which for
    America/Los_Angeles is -07:53.
    """

    def offset_django_forms_would_use() -> datetime.timedelta | None:
        naive = datetime.datetime(2025, 6, 13, 15, 27, 53)
        return naive.replace(tzinfo=timezone.get_current_timezone()).utcoffset()

    assert run_middleware(offset_django_forms_would_use) == [datetime.timedelta(hours=-7)]
