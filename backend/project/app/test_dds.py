"""双明手复盘：算得出表，算不出就安静地降级。"""

from __future__ import annotations

import pytest

import app.dds
from app.models import Hand


@pytest.mark.django_db
def test_the_dd_table_covers_every_denomination(usual_setup: Hand) -> None:
    analysis = app.dds.analyse_board(usual_setup.board)

    assert analysis is not None
    assert set(analysis.tricks) == {"S", "H", "D", "C", "NT"}

    for seat_tricks in analysis.tricks.values():
        assert set(seat_tricks) == {"N", "E", "S", "W"}
        assert all(0 <= tricks <= 13 for tricks in seat_tricks.values())

    # Partners' bests are what the summary line talks about.
    assert analysis.best_for_ns == max(
        max(seat["N"], seat["S"]) for seat in analysis.tricks.values()
    )
    assert analysis.best_for_ew == max(
        max(seat["E"], seat["W"]) for seat in analysis.tricks.values()
    )


@pytest.mark.django_db
def test_the_analysis_is_cached(usual_setup: Hand) -> None:
    first = app.dds.analyse_board(usual_setup.board)
    second = app.dds.analyse_board(usual_setup.board)

    assert first == second


@pytest.mark.django_db
def test_the_finished_hand_page_shows_the_table(usual_setup: Hand) -> None:
    from django.test import Client
    from django.urls import reverse

    hand = usual_setup
    hand.is_complete = True
    hand.save(update_fields=["is_complete"])

    response = Client().get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))

    assert response.status_code == 200
    assert "双明手复盘" in response.content.decode()
