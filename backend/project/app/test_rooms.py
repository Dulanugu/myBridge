"""私人房间：开房、按房间号加入、挑座位、坐满四个人后手动开赛。"""

from __future__ import annotations

import datetime

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse
from django.utils import timezone

import app.models.tournament
import app.practice
from app.models import Player, Tournament, TournamentSignup
from app.testutils import play_out_hand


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


def _sit(player: Player, room: Tournament, seat: str) -> int:
    return _client_for(player).post(
        reverse("app:room-seat", kwargs={"code": room.join_code, "seat": seat})
    ).status_code


def _start(room: Tournament, player: Player) -> int:
    return _client_for(player).post(
        reverse("app:room-start", kwargs={"code": room.join_code})
    ).status_code


def _sit_bot(player: Player, room: Tournament, seat: str) -> int:
    return _client_for(player).post(
        reverse("app:room-bot", kwargs={"code": room.join_code, "seat": seat})
    ).status_code

def _set_boards(player: Player, room: Tournament, *, boards: int, first_board: int) -> int:
    return _client_for(player).post(
        reverse("app:room-boards", kwargs={"code": room.join_code}),
        {"boards": boards, "first_board": first_board},
    ).status_code


def _seats(room: Tournament) -> dict[str, str | None]:
    return {
        row.seat: row.player.name if row.player is not None else None
        for row in room.room_seats.select_related("player__user")
    }


def _fill_room(room: Tournament, names: tuple[str, ...] = ("bob", "carol", "dave")):
    players = []
    for name in names:
        player = _human_player(name)
        assert _join_room(player, room) == 302
        players.append(player)
    return players


@pytest.mark.django_db
def test_the_lobby_renders_for_anonymous_visitors() -> None:
    response = Client().get(reverse("app:lobby"))
    assert response.status_code == 200
    assert "大厅" in response.content.decode()


@pytest.mark.django_db
def test_creating_a_room_seats_you_and_mints_no_computer_partner() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    assert room.join_code is not None
    assert len(room.join_code) == app.models.tournament.ROOM_CODE_LENGTH
    assert _seats(room) == {"N": "alice", "E": None, "S": None, "W": None}

    alice.refresh_from_db()
    assert alice.partner is None
    assert not TournamentSignup.objects.filter(tournament=room).exists()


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
def test_joining_by_code_takes_a_free_seat_and_caps_the_room_at_four() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    _fill_room(room, ("bob", "carol", "dave"))
    assert sorted(name for name in _seats(room).values() if name) == [
        "alice",
        "bob",
        "carol",
        "dave",
    ]

    erin = _human_player("erin")
    assert _join_room(erin, room) == 302
    erin.refresh_from_db()
    assert erin.name not in _seats(room).values()


@pytest.mark.django_db
def test_a_player_can_move_to_any_free_seat() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    assert _seats(room)["N"] == "alice"

    assert _sit(alice, room, "S") == 302
    assert _seats(room) == {"N": None, "E": None, "S": "alice", "W": None}

    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    assert _seats(room)["N"] == "bob"

    # Moving onto an occupied seat is refused; the free one works.
    assert _sit(bob, room, "S") == 302
    assert _seats(room)["S"] == "alice"
    assert _seats(room)["N"] == "bob"
    assert _sit(bob, room, "W") == 302
    assert _seats(room)["W"] == "bob"
    assert _seats(room)["N"] is None


@pytest.mark.django_db
def test_starting_waits_for_four_players_then_honours_the_chosen_seats() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    bob = _human_player("bob")
    assert _join_room(bob, room) == 302

    assert _start(room, alice) == 302
    assert not room.hands().exists()

    carol = _human_player("carol")
    dave = _human_player("dave")
    assert _join_room(carol, room) == 302
    assert _join_room(dave, room) == 302

    # Joining fills the first free seat in table order: alice N, bob E, carol S,
    # dave W.  The deal must line up with that.
    assert _seats(room) == {"N": "alice", "E": "bob", "S": "carol", "W": "dave"}

    assert _start(room, alice) == 302
    assert room.hands().count() == 1
    assert TournamentSignup.objects.filter(tournament=room).count() == 4

    hand = room.hands().first()
    assert hand is not None
    assert (hand.North.name, hand.East.name) == ("alice", "bob")
    assert (hand.South.name, hand.West.name) == ("carol", "dave")

    alice.refresh_from_db()
    assert alice.current_hand is not None


@pytest.mark.django_db
def test_only_room_members_can_start() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    _fill_room(room, ("bob", "carol", "dave"))

    carol = _human_player("carol2")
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
def test_private_rooms_cannot_use_the_public_start_button() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    response = _client_for(alice).post(
        reverse("app:tournament-start", kwargs={"pk": room.pk})
    )
    assert response.status_code == 403
    assert not room.hands().exists()


@pytest.mark.django_db
def test_leaving_the_table_deletes_the_room() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302
    assert _start(room, alice) == 302

    hand = room.hands().first()
    assert hand is not None
    alice.refresh_from_db()
    assert alice.current_hand == hand

    bot_pks = {
        getattr(hand, name).pk for name in hand.direction_names if getattr(hand, name).synthetic
    }
    assert bot_pks

    response = _client_for(alice).post(reverse("app:hand-leave", kwargs={"pk": hand.pk}))
    assert response.status_code == 302

    assert not Tournament.objects.filter(pk=room.pk).exists()
    # Deleting the room must not take the accounts of the people who were in it.
    assert Player.objects.filter(pk__in=bot_pks).count() == len(bot_pks)
    alice.refresh_from_db()
    assert alice.current_hand_id is None


@pytest.mark.django_db
def test_a_room_will_not_re_seat_somebody_signed_up_elsewhere() -> None:
    alice = _human_player("alice")
    bob = _human_player("bob")
    alice.partner_with(bob)
    elsewhere = Tournament.objects.create(
        signup_deadline=timezone.now() + datetime.timedelta(hours=1)
    )
    elsewhere.sign_up_player_and_partner(alice)

    room = _create_room(alice)
    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302

    assert _start(room, alice) == 302

    assert not room.hands().exists(), "re-seating must not silently withdraw them"
    alice.refresh_from_db()
    assert alice.partner == bob


@pytest.mark.django_db
def test_chosen_seats_are_in_place_before_any_bot_bids() -> None:
    alice = _human_player("alice")  # North, and North deals, so she opens the auction
    room = _create_room(alice)
    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302

    assert _start(room, alice) == 302

    hand = room.hands().first()
    assert hand is not None
    assert hand.North == alice
    # The computers must not have bid from the movement's seating before the room's
    # chosen seats were written into the hand.
    assert not hand.calls.exists()


@pytest.mark.django_db
def test_a_director_cannot_open_a_room() -> None:
    alice = _human_player("alice")
    alice.is_director = True
    alice.save(update_fields=["is_director"])

    _client_for(alice).post(reverse("app:room-create"))

    assert not Tournament.objects.filter(is_private=True).exists()


@pytest.mark.django_db
def test_a_director_cannot_take_a_room_seat() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    bob.is_director = True
    bob.save(update_fields=["is_director"])

    _join_room(bob, room)
    _sit(bob, room, "E")

    assert "bob" not in _seats(room).values()


@pytest.mark.django_db
def test_a_started_room_sends_its_members_to_their_hand() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    _fill_room(room, ("carol", "dave"))
    _start(room, alice)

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
def test_the_room_state_endpoint_notices_a_second_player_joining() -> None:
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
def test_the_room_state_endpoint_changes_when_somebody_moves_seat() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    state_url = reverse("app:room-state", kwargs={"code": room.join_code})

    before = Client().get(state_url).json()["state"]
    assert _sit(alice, room, "W") == 302
    after = Client().get(state_url).json()["state"]

    assert after != before


@pytest.mark.django_db
def test_the_room_state_endpoint_sends_a_seated_viewer_to_their_hand() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302
    _fill_room(room, ("carol", "dave"))
    _start(room, alice)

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


def _play_out_room(room: Tournament) -> None:
    """Play every board the room deals, including the ones each completion creates."""
    for _ in range(10):
        room.refresh_from_db()
        if room.is_complete:
            return
        hand = room.hands().filter(is_complete=False).first()
        if hand is None:
            return
        play_out_hand(hand)
    raise AssertionError(f"{room} did not finish")


@pytest.mark.django_db
def test_a_finished_room_offers_another_with_the_same_code_and_players() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    _fill_room(room, ("bob", "carol", "dave"))
    _start(room, alice)

    _play_out_room(room)
    assert room.is_complete

    code = room.join_code
    response = _client_for(alice).post(reverse("app:room-again", kwargs={"code": code}))
    assert response.status_code == 302

    promoted = Tournament.objects.get(join_code=code)
    assert promoted.pk != room.pk
    assert promoted.is_private
    assert not promoted.is_complete
    assert not promoted.hands().exists()
    assert sorted(name for name in _seats(promoted).values() if name) == [
        "alice",
        "bob",
        "carol",
        "dave",
    ]

    room.refresh_from_db()
    assert room.join_code is None


@pytest.mark.django_db
def test_a_finished_room_is_not_restarted_for_outsiders() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    _fill_room(room, ("bob", "carol", "dave"))
    _start(room, alice)
    _play_out_room(room)

    erin = _human_player("erin")
    response = _client_for(erin).post(
        reverse("app:room-again", kwargs={"code": room.join_code})
    )
    assert response.status_code == 403
    assert Tournament.objects.get(pk=room.pk).is_complete


@pytest.mark.django_db
def test_a_running_room_cannot_be_restarted() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    response = _client_for(alice).post(
        reverse("app:room-again", kwargs={"code": room.join_code})
    )
    assert response.status_code == 302
    assert not room.is_complete
    assert room.join_code is not None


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
def test_leaving_frees_your_seat() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    response = _client_for(alice).post(
        reverse("app:room-leave", kwargs={"code": room.join_code})
    )
    assert response.status_code == 302
    assert all(name is None for name in _seats(room).values())

@pytest.mark.django_db
def test_only_the_owner_can_put_a_bot_in_a_seat() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302

    # Bob (not the owner) asks for a bot: nothing happens.  (Bob himself sits E,
    # so use S, which is still free.)
    assert _sit_bot(bob, room, "S") == 302
    assert _seats(room)["S"] is None

    # Alice (the owner) can fill the seat with a computer.
    assert _sit_bot(alice, room, "S") == 302
    assert _seats(room)["S"] is not None
    bot = room.room_seats.get(seat="S").player
    assert bot is not None and bot.synthetic

    # And can take it back out again.
    assert _sit_bot(alice, room, "S") == 302
    assert _seats(room)["S"] is None


@pytest.mark.django_db
def test_a_second_bot_does_not_reuse_the_first_one() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)

    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302

    bots = [room.room_seats.get(seat=seat).player for seat in ("E", "S", "W")]
    assert all(bot is not None and bot.synthetic for bot in bots)
    assert len({bot.pk for bot in bots}) == 3

@pytest.mark.django_db
def test_a_bot_sitting_north_opens_the_auction_on_start() -> None:
    """Regression: a bot in the first-to-act seat used to sit there forever."""
    alice = _human_player("alice")
    room = _create_room(alice)  # alice takes North
    assert _sit(alice, room, "S") == 302
    for seat in ("N", "E", "W"):
        assert _sit_bot(alice, room, seat) == 302

    assert _start(room, alice) == 302

    hand = room.hands().first()
    assert hand is not None
    assert hand.North.synthetic
    assert hand.calls.exists(), "the North bot never called"


@pytest.mark.django_db
def test_a_human_and_a_bot_can_be_partners() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)  # alice North
    assert _sit_bot(alice, room, "S") == 302
    bob = _human_player("bob")
    assert _join_room(bob, room) == 302  # takes East
    assert _sit_bot(alice, room, "W") == 302

    assert _start(room, alice) == 302

    hand = room.hands().first()
    assert hand is not None
    assert hand.North.partner == hand.South
    assert hand.South.synthetic

@pytest.mark.django_db
def test_bots_keep_playing_after_a_board_finishes() -> None:
    """Finishing a board deals the next one; its first bot must not sit there."""
    alice = _human_player("alice")
    room = _create_room(alice)  # alice North, so board 1 opens with the human
    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302
    assert _start(room, alice) == 302

    first = room.hands().first()
    assert first is not None
    play_out_hand(first)

    room.refresh_from_db()
    nxt = room.hands().filter(is_complete=False).first()
    assert nxt is not None, "finishing a board should deal the next one"

    app.practice.advance_bots_for_tournament(room)

    assert nxt.calls.exists(), "the bot on turn in the new board never acted"


@pytest.mark.django_db
def test_again_keeps_the_board_settings() -> None:
    alice = _human_player("alice")
    room = _create_room(alice)
    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302
    assert _set_boards(alice, room, boards=4, first_board=5) == 302
    assert _start(room, alice) == 302
    _play_out_room(room)
    room.refresh_from_db()
    assert room.is_complete

    code = room.join_code
    assert _client_for(alice).post(reverse("app:room-again", kwargs={"code": code})).status_code == 302
    promoted = Tournament.objects.get(join_code=code)
    assert promoted.boards_per_round_per_table == 4
    assert promoted.first_board_number == 5


@pytest.mark.django_db
def test_starting_a_room_drops_signups_that_are_not_seated() -> None:
    """Signups are how the room deals hands, not a side door into it.

    A stray pair in the table (the old direct-signup hole) used to make the pair count
    odd, and the room then silently waited forever instead of starting.
    """
    alice = _human_player("alice")
    room = _create_room(alice)

    eve = _human_player("eve")
    frank = _human_player("frank")
    eve.partner_with(frank)
    TournamentSignup.objects.create(tournament=room, player=eve)
    TournamentSignup.objects.create(tournament=room, player=frank)

    for seat in ("E", "S", "W"):
        assert _sit_bot(alice, room, seat) == 302

    assert _start(room, alice) == 302

    room.refresh_from_db()
    assert room.hands().exists()
    assert not TournamentSignup.objects.filter(
        tournament=room, player__in=(eve, frank)
    ).exists()
