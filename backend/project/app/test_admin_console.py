"""管理台：管理员（staff）管人和机器人；裁判权限从这里发出去。

注意这套测试**没有按用户要求在本机跑过**（他说做完先不要跑），第一次跑会在 CI 里。
"""

import datetime

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.utils import timezone

import app.models
from app.testutils import create_a_tournament


def _a_staff() -> auth_models.User:
    user = auth_models.User.objects.create_user("boss", password="not-a-real-password")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def _a_player(name: str = "regular") -> app.models.Player:
    return app.models.Player.objects.create(user=auth_models.User.objects.create_user(name))


def _an_old_robot(name_prefix: str = "_") -> app.models.Player:
    """A synthetic player as if it had been left over from an earlier session."""
    robot = app.models.Player.objects.create_synthetic()
    app.models.Player.objects.filter(pk=robot.pk).update(
        created=timezone.now() - datetime.timedelta(hours=2)
    )
    robot.refresh_from_db()
    return robot


@pytest.mark.django_db
def test_only_an_admin_may_open_the_console() -> None:
    _a_player()
    client = Client()

    assert not client.login(username="regular", password="x")
    client.force_login(auth_models.User.objects.get(username="regular"))
    assert client.get("/console/").status_code == 403

    client.force_login(_a_staff())
    body = client.get("/console/").content.decode()
    assert "管理台" in body
    assert "给选手发裁判权限" in body or "设为裁判" in body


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
def test_a_robot_may_not_be_made_a_director() -> None:
    robot = app.models.Player.objects.create_synthetic()
    client = Client()
    client.force_login(_a_staff())

    client.post(f"/console/player/{robot.pk}/director/")

    robot.refresh_from_db()
    assert not robot.is_director


@pytest.mark.django_db
def test_an_idle_robot_can_be_retired_but_one_that_played_may_not() -> None:
    client = Client()
    client.force_login(_a_staff())

    idle = _an_old_robot()
    client.post(f"/console/player/{idle.pk}/retire/")
    assert not app.models.Player.objects.filter(pk=idle.pk).exists()

    # A robot at a table has hands pointing at it, and Hand's seat columns cascade:
    # deleting it would take the hand with it.
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    played = hand.North
    app.models.Player.objects.filter(pk=played.pk).update(
        created=timezone.now() - datetime.timedelta(hours=2)
    )

    client.post(f"/console/player/{played.pk}/retire/")
    assert app.models.Player.objects.filter(pk=played.pk).exists(), "a hand's player was deleted"


@pytest.mark.django_db
def test_an_admin_can_clear_a_seat() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    seated = hand.North
    assert seated.current_hand_id == hand.pk

    client = Client()
    client.force_login(_a_staff())
    client.post(f"/console/player/{seated.pk}/unseat/")

    seated.refresh_from_db()
    hand.refresh_from_db()
    assert seated.current_hand_id is None
    assert hand.is_abandoned


@pytest.mark.django_db
def test_an_admin_can_open_a_new_account() -> None:
    client = Client()
    client.force_login(_a_staff())

    response = client.post(
        "/console/user/create/",
        {"username": "newbie", "password": "a-long-enough-password-42", "is_director": "on"},
    )

    assert response.status_code == 302
    user = auth_models.User.objects.get(username="newbie")
    assert user.check_password("a-long-enough-password-42")
    player = app.models.Player.objects.get(user=user)
    assert player.is_director
    assert not user.is_staff


@pytest.mark.django_db
def test_opening_an_account_with_a_taken_name_is_refused() -> None:
    _a_player("taken")
    client = Client()
    client.force_login(_a_staff())

    client.post("/console/user/create/", {"username": "taken", "password": "whatever-long-42"})

    assert auth_models.User.objects.filter(username="taken").count() == 1


@pytest.mark.django_db
def test_an_admin_can_set_somebodys_password() -> None:
    player = _a_player("forgetful")
    client = Client()
    client.force_login(_a_staff())

    client.post(f"/console/player/{player.pk}/password/", {"password": "brand-new-password-42"})

    player.user.refresh_from_db()
    assert player.user.check_password("brand-new-password-42")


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
def test_a_practice_table_is_not_listed_as_a_tournament() -> None:
    """Each practice deal makes a Tournament; listing them filled the page with junk."""
    practice = app.models.Tournament.objects.create(is_practice=True, auto_play_after_seconds=60)
    real = create_a_tournament(stage="open", num_pairs=2, boards_per_round_per_table=1)

    client = Client()
    client.force_login(_a_player("looker").user)
    body = client.get("/tournament/").content.decode()

    assert f"/tournament/{real.pk}/" in body
    assert f"/tournament/{practice.pk}/" not in body
