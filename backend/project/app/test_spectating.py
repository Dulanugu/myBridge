"""观战：who gets to watch a live table, and what the pages offer them."""

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client, RequestFactory

import app.models
from app.bot_driver import advance_due_bots
from app.channelmanager import MyChannelManager
from app.live_tables import live_hand_rows
from app.sse_channels import SSEChannels
from app.testutils import create_a_tournament
from app.visibility import HandViewMode, hand_access


def _spectator(name: str = "onlooker") -> app.models.Player:
    user = auth_models.User.objects.create_user(name)
    return app.models.Player.objects.create(user=user)


@pytest.mark.django_db
def test_the_page_lists_live_hands_for_whoever_is_looking() -> None:
    """Before this, the tournament page listed no hands at all -- no door to spectating."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    player = hand.North
    director = _spectator("dir")
    director.is_director = True
    director.save()
    stranger = _spectator("watch")

    assert [row["label"] for row in live_hand_rows(tournament, player)] == ["回到牌桌"]
    assert [row["label"] for row in live_hand_rows(tournament, director)] == ["裁判查看"]
    assert [row["label"] for row in live_hand_rows(tournament, stranger)] == ["观战"]


@pytest.mark.django_db
def test_the_tournament_page_shows_the_watch_links() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    live = list(tournament.hands())
    assert live, "a playing tournament should have hands"

    client = Client()
    client.force_login(_spectator("watcher").user)
    body = client.get(f"/tournament/{tournament.pk}/").content.decode()

    assert "正在打" in body
    for hand in live:
        assert f"/hand/{hand.pk}/" in body, "no link to a live hand"
    assert "观战" in body


@pytest.mark.django_db
def test_a_single_table_can_be_watched_while_it_is_played() -> None:
    """A room has one table, so nobody else will ever play this board: watching is safe."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    assert hand.board.has_only_one_table()
    # ... but it is still being played, so the movement still says "someone will play it".
    assert hand.board.will_be_played_again()

    tournament.kibitz_delay_seconds = 0
    tournament.save(update_fields=["kibitz_delay_seconds"])
    access = hand_access(hand=hand, viewer=_spectator())
    assert access.mode is HandViewMode.read_only


@pytest.mark.django_db
def test_the_people_playing_still_get_the_interactive_page() -> None:
    """A single-table board is watchable, but its four players must keep playing it."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    for name in ("North", "South", "East", "West"):
        seat_player = getattr(hand, name)
        assert hand_access(hand=hand, viewer=seat_player).mode is HandViewMode.interactive


@pytest.mark.django_db
def test_a_multi_table_board_needs_a_kibitz_delay_before_strangers_may_watch() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    viewer = _spectator()
    # The new default is a non-zero delay, so turn it off to test the strict case.
    tournament.kibitz_delay_seconds = 0
    tournament.save(update_fields=["kibitz_delay_seconds"])
    assert hand_access(hand=hand, viewer=viewer).mode is HandViewMode.forbidden

    tournament.kibitz_delay_seconds = 30
    tournament.save(update_fields=["kibitz_delay_seconds"])
    hand.refresh_from_db()
    assert hand_access(hand=hand, viewer=viewer).mode is HandViewMode.read_only


@pytest.mark.django_db
def test_bots_move_without_anybody_clicking() -> None:
    """The whole point of the clock's bot tick: a computer seat has no page to click."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    before = hand.call_set.count() + hand.play_set.count()
    moved = advance_due_bots()
    hand.refresh_from_db()
    after = hand.call_set.count() + hand.play_set.count()

    assert moved >= 1
    assert after > before

@pytest.mark.django_db
def test_every_table_is_visited_even_when_one_is_blocked(monkeypatch) -> None:
    """Taking `.first()` used to let one table's human turn block every other table."""
    tournament = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    hands = list(tournament.hands().order_by("pk"))
    assert len(hands) == 2, "two tables"

    blocked, wanted = hands[0].pk, hands[1].pk
    visited: list[int] = []

    def fake_advance(hand) -> int:
        visited.append(hand.pk)
        return 0 if hand.pk == blocked else 1

    monkeypatch.setattr(app.practice, "advance_bots", fake_advance)
    moved = app.practice.advance_bots_for_tournament(tournament)

    assert set(visited) == {blocked, wanted}, "a table was skipped"
    assert moved >= 1

@pytest.mark.django_db
def test_the_watch_page_lays_every_hand_out_on_the_table() -> None:
    """A director -- and the audience -- want the table, with every seat face up."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    director = _spectator("table_dir")
    director.is_director = True
    director.save()

    client = Client()
    client.force_login(director.user)
    body = client.get(f"/hand/{hand.pk}/").content.decode()

    assert "bridge-table--reveal" in body, "no table on the watch page"
    reveal = body.split("bridge-table--reveal", 1)[1].split('id="four-hands"', 1)[0]
    assert reveal.count("pcard is-static") == 52, "not every card is face up on the table"
    assert "card-back" not in reveal, "a card back leaked into the table"
    assert "裁判视角" in body
    assert "打开裁判台" in body


@pytest.mark.django_db
def test_the_room_page_offers_the_watch_button_too() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    tournament.is_private = True
    tournament.join_code = "ABC234"
    tournament.save(update_fields=["is_private", "join_code"])
    hand = tournament.hands().first()
    assert hand is not None

    client = Client()
    client.force_login(_spectator("room_watcher").user)
    body = client.get(f"/room/{tournament.join_code}/").content.decode()

    assert "正在打" not in body  # the room page has its own wording
    assert f"/hand/{hand.pk}/" in body
    assert "观战" in body


@pytest.mark.django_db
def test_whoever_may_watch_the_page_may_read_its_channel() -> None:
    """观战页靠这一桌的 SSE 通道自己刷新，所以通道的许可必须跟页面一致。

    以前这里只允许"在这桌打过这副牌的人"，于是裁判、管理员、观众虽然能打开页面，
    却订阅不到任何东西，只能自己按刷新。
    """
    manager = MyChannelManager()
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    channel = SSEChannels.table_html(hand.pk)

    # 单桌：外人可以旁观（页面允许），通道也就允许。
    tournament.kibitz_delay_seconds = 0
    tournament.save(update_fields=["kibitz_delay_seconds"])
    hand.refresh_from_db()
    assert manager.can_read_channel(_spectator("watcher").user, channel)

    # 两桌且没有观战延迟：页面不让看，通道也不给。
    busy = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    busy.kibitz_delay_seconds = 0
    busy.save(update_fields=["kibitz_delay_seconds"])
    hidden = busy.hands().first()
    assert hidden is not None
    assert not manager.can_read_channel(_spectator("nosy").user, SSEChannels.table_html(hidden.pk))

    # 有观战延迟就又能看了（页面看到的是延迟后的牌局）。
    busy.kibitz_delay_seconds = 30
    busy.save(update_fields=["kibitz_delay_seconds"])
    assert manager.can_read_channel(_spectator("kibitzer").user, SSEChannels.table_html(hidden.pk))


@pytest.mark.django_db
def test_a_referee_reads_the_channel_of_a_hand_he_never_played() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    tournament.kibitz_delay_seconds = 0
    tournament.save(update_fields=["kibitz_delay_seconds"])
    hand = tournament.hands().first()
    assert hand is not None

    director = _spectator("channel_dir")
    director.is_director = True
    director.save()

    assert MyChannelManager().can_read_channel(director.user, SSEChannels.table_html(hand.pk))


@pytest.mark.django_db
def test_the_administrator_account_reads_the_channel_without_a_player() -> None:
    """管理员账号没有 Player，但页面允许他看任何一局，所以通道也放开。"""
    tournament = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    user = auth_models.User.objects.create_user("admin_no_player", is_staff=True)
    assert getattr(user, "player", None) is None

    manager = MyChannelManager()
    channel = SSEChannels.table_html(hand.pk)
    assert manager.can_read_channel(user, channel)

    request = RequestFactory().get(f"/events/all/?hand={hand.pk}")
    request.user = user
    assert channel in manager.get_channels_for_request(request, {})


@pytest.mark.django_db
def test_the_live_fragment_follows_the_same_rule_as_the_page() -> None:
    """`/hand/<pk>/live/` 是 htmx 换内容用的，不能成为绕过权限的后门。"""
    tournament = create_a_tournament(stage="playing", num_pairs=4, boards_per_round_per_table=1)
    tournament.kibitz_delay_seconds = 0
    tournament.save(update_fields=["kibitz_delay_seconds"])
    hand = tournament.hands().first()
    assert hand is not None

    client = Client()
    client.force_login(_spectator("fragment_nosy").user)
    assert client.get(f"/hand/{hand.pk}/live/").status_code == 403

    tournament.kibitz_delay_seconds = 30
    tournament.save(update_fields=["kibitz_delay_seconds"])
    assert client.get(f"/hand/{hand.pk}/live/").status_code == 200

    director = _spectator("fragment_dir")
    director.is_director = True
    director.save()
    client.force_login(director.user)
    assert client.get(f"/hand/{hand.pk}/live/").status_code == 200
