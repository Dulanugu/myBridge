"""Partnering is mutual: an invitation, not a one-sided takeover."""

import pytest
from django.contrib import auth
from django.test import Client
from django.urls import reverse

from app.models import PartnershipInvite, Player
from app.testutils import create_a_tournament


def _a_player(name: str, *, director: bool = False) -> Player:
    user = auth.models.User.objects.create_user(name, password=".")
    return Player.objects.create(user=user, is_director=director)


@pytest.mark.django_db
def test_inviting_someone_does_not_partner_them_until_they_accept() -> None:
    a = _a_player("inviter")
    b = _a_player("invitee")

    client = Client()
    client.force_login(a.user)
    response = client.post(
        reverse("app:player", kwargs={"pk": b.pk}),
        {"action": "partnerup", "next": "/"},
    )
    assert response.status_code == 302

    a.refresh_from_db()
    b.refresh_from_db()
    assert a.partner is None and b.partner is None
    invite = PartnershipInvite.objects.get(from_player=a, to_player=b)

    # It is the invitee's page that offers accept/decline.
    invitee = Client()
    invitee.force_login(b.user)
    body = invitee.get(reverse("app:player")).content.decode()
    assert reverse("app:partnership-invite-respond", kwargs={"pk": invite.pk}) in body

    response = invitee.post(
        reverse("app:partnership-invite-respond", kwargs={"pk": invite.pk}),
        {"action": "accept"},
    )
    assert response.status_code == 302

    a.refresh_from_db()
    b.refresh_from_db()
    assert a.partner == b and b.partner == a
    assert not PartnershipInvite.objects.filter(pk=invite.pk).exists()


@pytest.mark.django_db
def test_only_the_invitee_can_accept_or_decline() -> None:
    a = _a_player("inviter2")
    b = _a_player("invitee2")
    c = _a_player("bystander")
    invite = PartnershipInvite.objects.create(from_player=a, to_player=b)

    client = Client()
    client.force_login(c.user)
    response = client.post(
        reverse("app:partnership-invite-respond", kwargs={"pk": invite.pk}),
        {"action": "accept"},
    )
    assert response.status_code == 403
    assert PartnershipInvite.objects.filter(pk=invite.pk).exists()


@pytest.mark.django_db
def test_declining_removes_the_invitation() -> None:
    a = _a_player("inviter3")
    b = _a_player("invitee3")
    invite = PartnershipInvite.objects.create(from_player=a, to_player=b)

    client = Client()
    client.force_login(b.user)
    response = client.post(
        reverse("app:partnership-invite-respond", kwargs={"pk": invite.pk}),
        {"action": "decline"},
    )
    assert response.status_code == 302
    assert not PartnershipInvite.objects.filter(pk=invite.pk).exists()
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.partner is None and b.partner is None


@pytest.mark.django_db
def test_only_you_can_flip_your_own_computer_checkbox() -> None:
    attacker = _a_player("attack")
    victim = _a_player("victim")

    client = Client()
    client.force_login(attacker.user)

    response = client.post(reverse("app:bot-checkbox-toggle", kwargs={"pk": victim.pk}))
    assert response.status_code == 403
    victim.refresh_from_db()
    assert not victim.allow_bot_to_play_for_me

    assert (
        client.post(reverse("app:bot-checkbox-toggle", kwargs={"pk": attacker.pk})).status_code
        == 200
    )
    attacker.refresh_from_db()
    assert attacker.allow_bot_to_play_for_me


@pytest.mark.django_db
def test_a_staff_account_can_read_a_completed_hand_transcript() -> None:
    """Staff have no Player; the transcript view must not assume they do."""
    tournament = create_a_tournament(stage="complete", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().filter(is_complete=True).first()
    assert hand is not None

    staff = auth.models.User.objects.create_user("staff-no-player", is_staff=True)
    client = Client()
    client.force_login(staff)
    response = client.get(reverse("app:serialized-hand-detail", kwargs={"pk": hand.pk}))
    assert response.status_code == 200


@pytest.mark.django_db
def test_open_access_is_a_director_tool() -> None:
    tournament = create_a_tournament(stage="complete", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().filter(is_complete=True).first()
    assert hand is not None

    ordinary = _a_player("not-a-director")
    client = Client()
    client.force_login(ordinary.user)
    assert (
        client.post(reverse("app:open-access-toggle", kwargs={"hand_pk": hand.pk})).status_code
        == 403
    )
    hand.refresh_from_db()
    assert not hand.open_access

    director = _a_player("real-director", director=True)
    client.force_login(director.user)
    assert (
        client.post(reverse("app:open-access-toggle", kwargs={"hand_pk": hand.pk})).status_code
        == 200
    )
    hand.refresh_from_db()
    assert hand.open_access


@pytest.mark.django_db
def test_bad_requests_get_an_answer_instead_of_a_five_hundred() -> None:
    player = _a_player("robustness")

    client = Client()
    client.force_login(player.user)

    bad_json = client.post(
        reverse("app:send_lobby_message"),
        data="{bad",
        content_type="application/json",
    )
    assert bad_json.status_code == 400

    assert client.get(reverse("app:hand-list"), {"played_by": "not-a-number"}).status_code == 200

    # No `next` field: it should still redirect rather than raise KeyError.
    assert client.post(reverse("app:player-create-synthetic-partner")).status_code == 302


@pytest.mark.django_db
def test_a_private_room_never_reaches_the_public_rss_feed() -> None:
    tournament = create_a_tournament(stage="complete", num_pairs=2, boards_per_round_per_table=1)
    tournament.is_private = True
    tournament.save(update_fields=["is_private"])
    hand = tournament.hands().filter(is_complete=True).first()
    assert hand is not None

    body = Client().get(reverse("app:tournaments-rss")).content.decode()
    assert reverse("app:hand-dispatch", kwargs={"pk": hand.pk}) not in body


@pytest.mark.django_db
def test_the_partnership_post_does_not_redirect_off_site() -> None:
    a = _a_player("redirect-a")
    b = _a_player("redirect-b")

    client = Client()
    client.force_login(a.user)
    response = client.post(
        reverse("app:player", kwargs={"pk": b.pk}),
        {"action": "partnerup", "next": "https://evil.example/x"},
    )
    assert response.status_code == 302
    assert "evil.example" not in response["Location"]
