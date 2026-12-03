"""私人房间：开房、按房间号加入、凑齐两对后手动开赛。"""

from __future__ import annotations

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse

import app.models.tournament
from app.models import Player, Tournament, TournamentSignup


def _human_player(name: str) -> Player:
    user = auth_models.User.objects.create_user(name)
    return Player.objects.create(user=user)


def _client_for(player: Player) -> Client:
    c = Client()
    c.force_login(player.user)
    return c


def _create_room(player: Player) -> Tournament:
    response = _client_for(player).post(reverse("app:room-create"))
    assert response.status_code == 302
    return Tournament.objects.get(is_private=True)


def _join_room(player: Player, room: Tournament) -> int:
    return _client_for(player).post(
        reverse("app:room-join"), {"code": room.join_code}
    ).status_code


@pytest.mark.django_db
def test_the_lobby_renders_for_anonymous_visitors() -> None:
    response = Client().get(reverse("app:lobby"))
    assert response.status_code == 200
    assert "大厅" in response.content.decode()


@pytest.mark.django_db
def test_creating_a_room_signs_you_up_with_a_computer_partner() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    assert room.join_code is not None
    assert len(room.join_code) == app.models.tournament.ROOM_CODE_LENGTH
    assert TournamentSignup.objects.filter(tournament=room).count() == 2

    alice.refresh_from_db()
    assert alice.partner is not None
    assert alice.partner.synthetic


@pytest.mark.django_db
def test_private_rooms_are_hidden_from_public_lists_and_new_tournaments() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    assert not Tournament.objects.open_for_signups().filter(pk=room.pk).exists()

    listed = _client_for(alice).get(reverse("app:tournament-list"))
    assert listed.status_code == 200
    assert room.join_code not in listed.content.decode()

    fresh, created = Tournament.objects.get_or_create_tournament_open_for_signups()
    assert created
    assert fresh.pk != room.pk


@pytest.mark.django_db
def test_joining_by_code_fills_the_second_pair_and_caps_the_room() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    assert TournamentSignup.objects.filter(tournament=room).count() == 4

    carol = _human_player("carol")
    assert _join_room(carol, room) == 302
    assert TournamentSignup.objects.filter(tournament=room).count() == 4
    assert not TournamentSignup.objects.filter(tournament=room, player=carol).exists()


@pytest.mark.django_db
def test_starting_waits_for_two_pairs_then_deals_the_room() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    start = reverse("app:room-start", kwargs={"code": room.join_code})
    assert _client_for(alice).post(start).status_code == 302
    assert not room.hands().exists()

    bob = _human_player("bob")
    assert _join_room(bob, room) == 302

    assert _client_for(alice).post(start).status_code == 302
    assert room.hands().count() == 1
    assert TournamentSignup.objects.filter(tournament=room).count() == 4

    alice.refresh_from_db()
    bob.refresh_from_db()
    assert alice.current_hand is not None
    assert bob.current_hand is not None
    assert alice.current_hand.pk == bob.current_hand.pk


@pytest.mark.django_db
def test_only_room_members_can_start() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302

    carol = _human_player("carol")
    response = _client_for(carol).post(
        reverse("app:room-start", kwargs={"code": room.join_code})
    )
    assert response.status_code == 403
    assert not room.hands().exists()


@pytest.mark.django_db
def test_the_public_tournament_page_redirects_a_private_room_to_the_room() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    response = _client_for(alice).get(
        reverse("app:tournament", kwargs={"pk": room.pk})
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("app:room", kwargs={"code": room.join_code})


@pytest.mark.django_db
def test_private_rooms_cannot_use_the_public_early_start() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    response = _client_for(alice).post(
        reverse("app:tournament-void-signup-deadline", kwargs={"pk": room.pk})
    )
    assert response.status_code == 403
    assert not room.hands().exists()


@pytest.mark.django_db
def test_a_started_room_sends_its_members_to_their_hand() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    _client_for(alice).post(reverse("app:room-start", kwargs={"code": room.join_code}))

    response = _client_for(bob).get(
        reverse("app:room", kwargs={"code": room.join_code})
    )
    assert response.status_code == 302
    assert "/hand/" in response["Location"]


@pytest.mark.django_db
def test_an_unknown_room_code_is_a_404() -> None:
    response = Client().get(reverse("app:room", kwargs={"code": "NOPE00"}))
    assert response.status_code == 404


@pytest.mark.django_db
def test_the_room_state_endpoint_notices_a_second_pair_joining() -> None:
    """The room page polls this; it has to change so the page knows to reload."""
    alice = _human_player("alice")
    room = _create_room(alice)
    state_url = reverse("app:room-state", kwargs={"code": room.join_code})

    before = Client().get(state_url).json()
    assert before["redirect"] is None

    bob = _human_player("bob")
    assert _join_room(bob, room) == 302

    after = Client().get(state_url).json()
    assert after["state"] != before["state"]


@pytest.mark.django_db
def test_the_room_state_endpoint_sends_a_seated_viewer_to_their_hand() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    _client_for(alice).post(reverse("app:room-start", kwargs={"code": room.join_code}))

    payload = _client_for(alice).get(
        reverse("app:room-state", kwargs={"code": room.join_code})
    ).json()

    assert payload["redirect"] is not None
    assert "/hand/" in payload["redirect"]


@pytest.mark.django_db
def test_the_room_state_endpoint_changes_when_a_director_pauses() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    state_url = reverse("app:room-state", kwargs={"code": room.join_code})

    before = Client().get(state_url).json()["state"]
    assert room.pause()
    after = Client().get(state_url).json()["state"]

    assert after != before


@pytest.mark.django_db
def test_the_lobby_fragments_render_for_anonymous_visitors() -> None:
    for name in ("app:lobby-my-rooms", "app:lobby-open-tournaments", "app:lobby-hands"):
        response = Client().get(reverse(name))
        assert response.status_code == 200, name


@pytest.mark.django_db
def test_the_lobby_lists_a_room_you_are_in() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    html = _client_for(alice).get(reverse("app:lobby-my-rooms")).content.decode()

    assert room.join_code in html


@pytest.mark.django_db
def test_the_tournament_state_endpoint_notices_a_new_signup() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    state_url = reverse("app:tournament-state", kwargs={"pk": room.pk})

    before = Client().get(state_url).json()["state"]

    bob = _human_player("bob")
    assert _join_room(bob, room) == 302

    after = Client().get(state_url).json()["state"]
    assert after != before


@pytest.mark.django_db
def test_the_tournament_state_endpoint_sends_a_seated_viewer_to_their_hand() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    _client_for(alice).post(reverse("app:room-start", kwargs={"code": room.join_code}))

    payload = _client_for(alice).get(
        reverse("app:tournament-state", kwargs={"pk": room.pk})
    ).json()

    assert "/hand/" in (payload["redirect"] or "")
