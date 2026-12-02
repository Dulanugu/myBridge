"""What a reconnecting client relies on: a fresh snapshot, and no double actions.

`base.html` reconnects its SSE stream and reloads the page when it returns, because
django-eventstream stores no history. These tests pin the server-side half of that
contract: the snapshot is current, and a retried request cannot apply twice.
"""

from __future__ import annotations

from django.test import Client
from django.urls import reverse

from app.models import Hand


def test_serialized_snapshot_changes_after_a_call(usual_setup: Hand) -> None:
    hand = usual_setup
    viewer = hand.North
    client = Client()
    client.force_login(viewer.user)

    url = reverse("app:serialized-hand-detail", kwargs={"pk": hand.pk})
    before = client.get(url, HTTP_ACCEPT="application/json")
    assert before.status_code == 200

    caller = hand.player_who_may_call
    assert caller is not None
    caller_client = Client()
    caller_client.force_login(caller.user)
    response = caller_client.post(reverse("app:call-post"), {"call": "Pass"})
    assert response.status_code == 200

    after = client.get(url, HTTP_ACCEPT="application/json")
    assert after.status_code == 200
    assert after.json()["xscript"] != before.json()["xscript"]


def test_retrying_a_call_after_reconnect_does_not_apply_it_twice(usual_setup: Hand) -> None:
    hand = usual_setup
    caller = hand.player_who_may_call
    assert caller is not None

    client = Client()
    client.force_login(caller.user)
    url = reverse("app:call-post")

    first = client.post(url, {"call": "Pass"})
    assert first.status_code == 200
    hand.refresh_from_db()
    assert hand.call_set.count() == 1

    # The next seat is on turn now; the same retry must be refused, not recorded.
    retry = client.post(url, {"call": "Pass"})
    assert retry.status_code == 403
    hand.refresh_from_db()
    assert hand.call_set.count() == 1
