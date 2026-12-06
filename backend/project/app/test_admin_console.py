"""管理台：只干一件事 —— 发/收裁判权限，页面就是普通用户和裁判两份名单。"""

import datetime

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client, RequestFactory
from django.utils import timezone

import app.models
from app.testutils import create_a_tournament
from app.views.console import console_view


def _a_staff() -> auth_models.User:
    user = auth_models.User.objects.create_user("boss", password="not-a-real-password")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def _a_player(name: str = "regular") -> app.models.Player:
    return app.models.Player.objects.create(user=auth_models.User.objects.create_user(name))


def _console_context(staff: auth_models.User) -> dict:
    request = RequestFactory().get("/console/")
    request.user = staff
    response = console_view(request)
    return response.context_data


@pytest.mark.django_db
def test_only_an_admin_may_open_the_console() -> None:
    _a_player()
    client = Client()

    client.force_login(auth_models.User.objects.get(username="regular"))
    assert client.get("/console/").status_code == 403

    client.force_login(_a_staff())
    body = client.get("/console/").content.decode()
    assert "管理台" in body
    assert "普通用户" in body
    assert "裁判" in body


@pytest.mark.django_db
def test_the_console_lists_users_and_directors_separately() -> None:
    normal = _a_player("normal")
    director = _a_player("director")
    director.is_director = True
    director.save(update_fields=["is_director"])

    context = _console_context(_a_staff())

    assert [row["name"] for row in context["directors"]] == [director.name]
    assert [row["name"] for row in context["users"]] == [normal.name]


@pytest.mark.django_db
def test_an_admin_can_give_and_take_away_director_rights() -> None:
    player = _a_player("to_be_director")
    client = Client()
    client.force_login(_a_staff())

    client.post(f"/console/player/{player.pk}/director/")
    player.refresh_from_db()
    assert player.is_director

    client.post(f"/console/player/{player.pk}/director/")
    player.refresh_from_db()
    assert not player.is_director


@pytest.mark.django_db
def test_promoting_drops_the_signup_and_demoting_allows_it_again() -> None:
    player = _a_player("promotee")
    partner = _a_player("promotee_partner")
    player.partner_with(partner)
    tournament = app.models.Tournament.objects.create(
        signup_deadline=timezone.now() + datetime.timedelta(hours=1)
    )
    tournament.sign_up_player_and_partner(player)
    assert app.models.TournamentSignup.objects.filter(tournament=tournament).count() == 2

    client = Client()
    client.force_login(_a_staff())
    client.post(f"/console/player/{player.pk}/director/")

    player.refresh_from_db()
    assert player.is_director
    # A referee does not play: their pair is out of the event.
    assert not app.models.TournamentSignup.objects.filter(tournament=tournament).exists()

    client.post(f"/console/player/{player.pk}/director/")
    player.refresh_from_db()
    assert not player.is_director
    tournament.sign_up_player_and_partner(player)
    assert app.models.TournamentSignup.objects.filter(tournament=tournament).count() == 2


@pytest.mark.django_db
def test_a_robot_is_not_listed_and_may_not_be_made_a_director() -> None:
    robot = app.models.Player.objects.create_synthetic()
    client = Client()
    client.force_login(_a_staff())

    context = _console_context(auth_models.User.objects.get(username="boss"))
    assert robot.name not in [row["name"] for row in context["users"]]
    assert robot.name not in [row["name"] for row in context["directors"]]

    client.post(f"/console/player/{robot.pk}/director/")
    robot.refresh_from_db()
    assert not robot.is_director


# ── 清理用的模型函数（管理台页面不再暴露，`tidy_tournaments` 命令仍在用） ──


@pytest.mark.django_db
def test_a_finished_tournament_is_closed_by_the_tidy_sweep() -> None:
    """The clock can miss these (it was down); somebody has to finish them off."""
    from app.models.tournament import close_forgotten_tournaments

    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    for hand in tournament.hands():
        hand.abandoned_because = "test"
        hand.save(update_fields=["abandoned_because"])

    closed = close_forgotten_tournaments()

    tournament.refresh_from_db()
    assert tournament.is_complete
    assert closed["completed"] >= 1


@pytest.mark.django_db
def test_the_tidy_sweep_releases_seats_left_on_finished_hands() -> None:
    from app.models.tournament import release_stale_seat_pointers

    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    hand.abandoned_because = "test"
    hand.save(update_fields=["abandoned_because"])

    released = release_stale_seat_pointers()

    assert released >= 4
    assert not app.models.Player.objects.filter(current_hand=hand).exists()


@pytest.mark.django_db
def test_the_tidy_sweep_dissolves_robot_pairs_nobody_needs() -> None:
    from app.models.tournament import release_idle_robot_pairs

    first = app.models.Player.objects.create_synthetic()
    second = app.models.Player.objects.create_synthetic()
    first.partner_with(second)

    dissolved = release_idle_robot_pairs()

    first.refresh_from_db()
    second.refresh_from_db()
    assert dissolved == 1
    assert first.partner is None and second.partner is None


@pytest.mark.django_db
def test_promoting_a_director_frees_both_room_seats() -> None:
    """A referee does not play; leaving the partner's seat behind wedges the room."""
    player = _a_player("room-promotee")
    partner = _a_player("room-partner")
    player.partner_with(partner)
    room = app.models.Tournament.objects.create_private_room()
    app.models.RoomSeat.objects.create(tournament=room, seat="N", player=player)
    app.models.RoomSeat.objects.create(tournament=room, seat="S", player=partner)

    client = Client()
    client.force_login(_a_staff())
    client.post(f"/console/player/{player.pk}/director/")

    player.refresh_from_db()
    assert player.is_director
    assert not app.models.RoomSeat.objects.filter(
        tournament=room, player__isnull=False
    ).exists()


@pytest.mark.django_db
def test_a_practice_table_is_not_listed_as_a_tournament() -> None:
    """Each practice deal makes a Tournament; listing them filled the page with junk."""
    practice = app.models.Tournament.objects.create(is_practice=True, auto_play_after_seconds=60)
    real = create_a_tournament(stage="open", num_pairs=2, boards_per_round_per_table=1)

    client = Client()
    client.force_login(_a_player("looker").user)
    body = client.get("/tournament/").content.decode()

    assert f"/tournament/{real.pk}/" in body
    assert f"/tournament/{practice.pk}/" not in body
