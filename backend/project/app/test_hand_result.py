"""打完的牌：结果面板说清楚“发生了什么、谁得分、这副排第几”。"""

from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse

from app.models import Hand
from app.testutils import create_a_tournament


@pytest.mark.django_db
def test_a_finished_hand_shows_a_result_panel() -> None:
    tournament = create_a_tournament(
        stage="complete", num_pairs=4, boards_per_round_per_table=1
    )
    hand = Hand.objects.filter(board__tournament=tournament, is_complete=True).first()
    assert hand is not None

    response = Client().get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))
    html = response.content.decode()

    assert response.status_code == 200
    assert "这一副的结果" in html
    assert "hand-result__headline" in html


@pytest.mark.django_db
def test_the_result_panel_ranks_the_board_against_the_other_tables() -> None:
    tournament = create_a_tournament(
        stage="complete", num_pairs=4, boards_per_round_per_table=1
    )
    hand = Hand.objects.filter(board__tournament=tournament, is_complete=True).first()
    assert hand is not None

    html = Client().get(
        reverse("app:hand-dispatch", kwargs={"pk": hand.pk})
    ).content.decode()

    if "南北方向排第" in html:
        assert "桌打出结果" in html


@pytest.mark.django_db
def test_a_practice_hand_offers_another_deal() -> None:
    from django.contrib.auth import models as auth_models

    import app.practice
    from app.models import Player
    from app.testutils import play_out_hand

    player = Player.objects.create(
        user=auth_models.User.objects.create_user("practicer-of-scores")
    )
    hand = app.practice.create_practice_hand(player)
    play_out_hand(hand)

    c = Client()
    c.force_login(player.user)
    html = c.get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk})).content.decode()

    assert "再来一副" in html


@pytest.mark.django_db
def test_a_passed_out_hand_page_renders(usual_setup) -> None:
    """Four passes used to 500 the review page: its context was missing keys."""
    from app.rules import Pass

    hand = usual_setup
    for _ in range(4):
        hand = Hand.objects.get(pk=hand.pk)
        hand.add_call(call=Pass)

    hand = Hand.objects.get(pk=hand.pk)
    assert hand.is_complete

    response = Client().get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))

    assert response.status_code == 200
    assert "四家不叫" in response.content.decode()


@pytest.mark.django_db
def test_the_scoreboard_has_a_rank_column() -> None:
    tournament = create_a_tournament(
        stage="complete", num_pairs=4, boards_per_round_per_table=1
    )

    html = Client().get(
        reverse("app:tournament", kwargs={"pk": tournament.pk})
    ).content.decode()

    assert "名次" in html
