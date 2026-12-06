from typing import cast

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.template.response import TemplateResponse
from django.test import RequestFactory
from pytest_django import DjangoAssertNumQueries

import bridge.card
import bridge.contract

from .models import Board, Hand, Player, Tournament
from .views.board import board_archive_view
from .views.hand import HandListView, _interactive_view, hand_serialized_view
from .views.misc import AuthedHttpRequest
from .views.tournament import tournament_view


def test__interactive_view_doesnt_do_a_shitton_of_queries(
    usual_setup: Hand, rf: RequestFactory, django_assert_max_num_queries: DjangoAssertNumQueries
) -> None:
    h = usual_setup

    def next_caller(current_caller):
        table = h.auction.table
        return table.get_lho(current_caller)

    caller = h.auction.allowed_caller()

    def c(call: bridge.contract.Call) -> None:
        nonlocal caller
        Hand.objects.get(pk=h.pk).add_call(call=call)
        caller = next_caller(caller)

    c(bridge.contract.Pass)
    c(bridge.contract.Pass)
    c(bridge.contract.Pass)
    c(bridge.contract.Bid(level=1, denomination=bridge.card.Suit.CLUBS))
    c(bridge.contract.Pass)
    c(bridge.contract.Pass)
    c(bridge.contract.Double)
    c(bridge.contract.Pass)
    c(bridge.contract.Pass)

    request = rf.get("/woteva/", data={"pk": h.pk})
    p = Player.objects.first()
    assert p is not None
    request.user = p.user

    with django_assert_max_num_queries(35):
        _interactive_view(cast(AuthedHttpRequest, request), h)


def test_tournament_detail_view_doesnt_do_a_shitton_of_queries(
    nearly_completed_tournament: Tournament,
    rf: RequestFactory,
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    request = rf.get("/woteva/")
    p = Player.objects.first()
    assert p is not None
    request.user = p.user

    # 20, not 13: live standings list every pair (with a boards-played count), the
    # signup pair count, the pre-dealt-board lookup that board creation does, one
    # query for the "正在打" panel (which hands are live right now), and one that
    # materializes the 已报名牌手 pairs.  That last query used to be a lazily
    # evaluated signup queryset, so it ran during render, outside this count.
    with django_assert_max_num_queries(20):
        tournament_view(cast(AuthedHttpRequest, request), "1")


def test_again_but_bigger(
    db: None, rf: RequestFactory, django_assert_max_num_queries: DjangoAssertNumQueries
) -> None:
    call_command("loaddata", "completed-tournament-20-players")

    request = rf.get("/woteva/")
    # Nobody is logged in.  The view reads the user only as
    # `getattr(request.user, "player", None)`, so this is the same measurement the
    # bare `None` this used to say produced.
    request.user = AnonymousUser()

    with django_assert_max_num_queries(171):
        tournament_view(cast(AuthedHttpRequest, request), "1")


def test_hand_list_view(
    nearly_completed_tournament: Tournament,
    rf: RequestFactory,
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    request = rf.get("/woteva/")
    request.user = AnonymousUser()

    with django_assert_max_num_queries(5):
        wat = HandListView.as_view()(request)
        assert isinstance(wat, TemplateResponse)
        wat.render()


@pytest.mark.parametrize(
    ["username", "expected_num_queries"],
    [
        ["Clint Eastwood", 5],
        [None, 2],
    ],
)
def test_board_archive_view(
    nearly_completed_tournament: Tournament,
    rf: RequestFactory,
    django_assert_max_num_queries: DjangoAssertNumQueries,
    username: str | None,
    expected_num_queries: int,
) -> None:
    request = rf.get("/woteva/")

    if username is None:
        request.user = AnonymousUser()
    else:
        request.user = Player.objects.get_by_name(username).user

    board = Board.objects.first()
    assert board is not None
    with django_assert_max_num_queries(expected_num_queries):
        board_archive_view(request, pk=board.pk)


def test_hand_serialzed_view(
    nearly_completed_tournament: Tournament,
    rf: RequestFactory,
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    request = rf.get("/woteva/", headers={"accept": "application/json"})
    player = Player.objects.first()
    assert player is not None
    request.user = player.user

    hand = Hand.objects.first()
    assert hand is not None

    # This does a fair number of queries, but they oughtn't be counted against hand_serialized_view.
    for t in Tournament.objects.all():
        t.get_movement()

    # Damn, 19 queries? wtf are they?
    with django_assert_max_num_queries(19):
        response = hand_serialized_view(cast(AuthedHttpRequest, request), pk=hand.pk)

    assert response.headers["Content-Type"].startswith("application/json")
    assert response.status_code == 200
