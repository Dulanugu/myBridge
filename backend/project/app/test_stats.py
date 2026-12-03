"""个人统计页：只算打完的比赛，分数取比赛分。"""

from __future__ import annotations

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse

import app.stats
from app.models import Hand, Player
from app.testutils import create_a_tournament


def _human(name: str) -> Player:
    return Player.objects.create(user=auth_models.User.objects.create_user(name))


@pytest.mark.django_db
def test_a_player_with_no_finished_tournaments_has_empty_stats() -> None:
    player = _human("idle")

    stats = app.stats.stats_for(player)

    assert stats.hands_played == 0
    assert stats.tournaments_played == 0
    assert stats.average_percent is None
    assert stats.best_percent is None


@pytest.mark.django_db
def test_a_completed_tournament_contributes_a_percentage() -> None:
    tournament = create_a_tournament(
        stage="complete", num_pairs=4, boards_per_round_per_table=1
    )
    hand = Hand.objects.filter(board__tournament=tournament).first()
    assert hand is not None
    player = hand.North

    stats = app.stats.stats_for(player)

    assert stats.hands_played >= 1
    assert stats.tournaments_played == 1
    assert stats.results[0].tournament == tournament
    assert stats.results[0].percent is not None
    assert stats.average_percent == stats.results[0].percent
    assert stats.best_percent == stats.results[0].percent


@pytest.mark.django_db
def test_an_unfinished_tournament_is_not_counted() -> None:
    tournament = create_a_tournament(
        stage="playing", num_pairs=4, boards_per_round_per_table=1
    )
    hand = Hand.objects.filter(board__tournament=tournament).first()
    assert hand is not None

    stats = app.stats.stats_for(hand.North)

    assert stats.tournaments_played == 0
    assert stats.hands_played == 0


@pytest.mark.django_db
def test_the_page_renders() -> None:
    player = _human("self")
    c = Client()
    c.force_login(player.user)

    response = c.get(reverse("app:player-stats", kwargs={"pk": player.pk}))

    assert response.status_code == 200
    assert "统计" in response.content.decode()
    assert "还没有打完的比赛" in response.content.decode()
