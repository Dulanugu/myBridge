import contextlib
from typing import Any

import humanize
from django import template
from django.conf import settings
from django.utils.html import format_html
from django.utils.timezone import now

import app.rendering
import app.zh

register = template.Library()

register.filter("hand_link", app.rendering.hand_link)


def gitlab_link(value: Any) -> str:
    version_blob = value
    del value

    commit_hash = None
    base_url = settings.GITLAB_HOMEPAGE
    with contextlib.suppress(ValueError):
        commit_hash, _ = version_blob.split(" ")
    if commit_hash:
        return format_html(base_url + "-/commit/{}", commit_hash)
    return base_url


register.filter("gitlab_link", gitlab_link)


def humanized_timestamp(value: Any) -> str:
    if value is None:
        return "无"

    delta = value - now()
    suffix = "前" if delta.total_seconds() < 0 else "后"
    return format_html("""（{}{}）""", _duration_zh(abs(delta)), suffix)


def _duration_zh(delta: Any) -> str:
    """A Chinese '3 天 5 小时' style duration, two units at most."""
    seconds = int(delta.total_seconds())
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)

    parts = []
    if days:
        parts.append(f"{days} 天")
    if hours:
        parts.append(f"{hours} 小时")
    if not days and minutes:
        parts.append(f"{minutes} 分钟")
    if not parts:
        parts.append("刚刚")
    return " ".join(parts[:2])


register.filter("humanized_timestamp", humanized_timestamp)


# Localisation (Chinese) for the handful of strings that come out of the `bridge`
# library rather than a template: call names and the two auction statuses are the
# only English it puts in front of a player.  The labels live in app/zh.py so the
# views and these filters can never disagree.
@register.filter("zh_call")
def zh_call(value: Any) -> str:
    return app.zh.call_text(value)


@register.filter("zh_status")
def zh_status(value: Any) -> str:
    return app.zh.auction_status(value)


@register.filter("zh_seat")
def zh_seat(value: Any) -> str:
    """北/东/南/西 for a Seat enum or its letter."""
    return app.zh.seat_text(getattr(value, "value", value))
