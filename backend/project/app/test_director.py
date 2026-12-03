"""裁判台：权限、看四家牌、暂停/恢复、人工改分、审计日志。"""

from __future__ import annotations

import datetime

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

import app.models
import app.utils.scoring
import app.visibility
from app.management.commands.ai_bot import get_next_hand
from app.models import DirectorAction, Hand, Player, ScoreAdjustment, Tournament
from app.models.tournament import advance_expired_tournaments
from app.rules import Pass, Seat
from app.testutils import create_a_tournament


def _director(hand: Hand) -> Player:
    p = hand.North
    p.is_director = True
    p.save()
    return p


@pytest.mark.django_db
def test_a_player_without_the_flag_is_refused(usual_setup: Hand) -> None:
    c = Client()
    c.force_login(usual_setup.North.user)

    response = c.get(reverse("app:director-dashboard", kwargs={"pk": usual_setup.board.tournament.pk}))
    assert response.status_code == 403
    assert "只有裁判" in response.text


@pytest.mark.django_db
def test_anonymous_visitors_are_sent_to_log_in(usual_setup: Hand) -> None:
    response = Client().get(
        reverse("app:director-dashboard", kwargs={"pk": usual_setup.board.tournament.pk})
    )
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


@pytest.mark.django_db
def test_a_director_gets_the_dashboard(usual_setup: Hand) -> None:
    director = _director(usual_setup)
    c = Client()
    c.force_login(director.user)

    response = c.get(reverse("app:director-dashboard", kwargs={"pk": usual_setup.board.tournament.pk}))
    assert response.status_code == 200
    assert "裁判台" in response.text


@pytest.mark.django_db
def test_a_director_sees_all_four_hands(usual_setup: Hand) -> None:
    hand = usual_setup
    director = _director(hand)

    assert (
        app.visibility.card_visibility_level(board=hand.board, viewer=director)
        is app.visibility.CardVisibility.everything
    )
    for seat in Seat:
        assert app.visibility.may_see_cards(hand=hand, seat=seat, viewer=director)

    c = Client()
    c.force_login(director.user)
    response = c.get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))
    assert response.status_code == 200


@pytest.mark.django_db
def test_a_director_is_the_only_one_who_sees_another_tables_hand() -> None:
    """Two tables play the same board; each only sees its own until it is over."""
    tournament = create_a_tournament(
        stage="playing", num_pairs=4, boards_per_round_per_table=1
    )
    hands = list(tournament.hands())
    assert len(hands) == 2
    here, there = hands
    assert here.board_id == there.board_id

    viewer = here.North
    assert not app.visibility.may_see_cards(hand=there, seat=Seat.NORTH, viewer=viewer)

    viewer.is_director = True
    viewer.save()
    assert app.visibility.may_see_cards(hand=there, seat=Seat.NORTH, viewer=viewer)


@pytest.mark.django_db
def test_viewing_a_hand_is_audited(usual_setup: Hand) -> None:
    hand = usual_setup
    director = _director(hand)
    c = Client()
    c.force_login(director.user)

    c.get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))

    assert DirectorAction.objects.filter(
        actor=director, kind=DirectorAction.KIND_VIEW_HAND, hand=hand
    ).exists()


@pytest.mark.django_db
def test_pause_blocks_calls_and_plays(usual_setup: Hand) -> None:
    hand = usual_setup
    tournament = hand.board.tournament

    assert tournament.pause()
    assert not tournament.pause(), "pausing twice must not claim it again"

    with pytest.raises(app.models.AuctionError, match="暂停"):
        hand.add_call(call=Pass)

    hand.refresh_from_db()
    assert tournament.resume()
    hand.add_call(call=Pass)
    assert hand.call_set.count() == 1


@pytest.mark.django_db
def test_resume_pushes_the_play_deadline_out_by_the_pause(usual_setup: Hand) -> None:
    tournament = usual_setup.board.tournament
    original_deadline = timezone.now() + datetime.timedelta(hours=1)
    Tournament.objects.filter(pk=tournament.pk).update(
        play_completion_deadline=original_deadline, paused_at=timezone.now() - datetime.timedelta(minutes=10)
    )

    tournament.refresh_from_db()
    assert tournament.resume()

    tournament.refresh_from_db()
    assert tournament.paused_at is None
    assert tournament.play_completion_deadline > original_deadline + datetime.timedelta(minutes=9)
    assert tournament.play_completion_deadline < original_deadline + datetime.timedelta(minutes=11)


@pytest.mark.django_db
def test_a_paused_tournament_does_not_time_out(usual_setup: Hand) -> None:
    tournament = usual_setup.board.tournament
    Tournament.objects.filter(pk=tournament.pk).update(
        play_completion_deadline=timezone.now() - datetime.timedelta(hours=1),
        paused_at=timezone.now(),
    )

    advance_expired_tournaments()

    tournament.refresh_from_db()
    assert not tournament.is_complete
    assert not usual_setup.is_abandoned


@pytest.mark.django_db
def test_the_bot_leaves_a_paused_tournament_alone() -> None:
    tournament = create_a_tournament(
        stage="playing", num_pairs=2, boards_per_round_per_table=1
    )
    tournament.tempo_seconds = 0
    tournament.auto_play_after_seconds = 0
    tournament.save()

    for hand in tournament.hands():
        for direction in ("North", "East", "South", "West"):
            player = getattr(hand, direction)
            player.allow_bot_to_play_for_me = True
            player.save()

    assert get_next_hand() is not None
    tournament.pause()
    assert get_next_hand() is None
    tournament.resume()
    assert get_next_hand() is not None


@pytest.mark.django_db
def test_an_adjustment_replaces_the_played_result_in_the_standings() -> None:
    tournament = create_a_tournament(
        stage="complete", num_pairs=6, boards_per_round_per_table=1
    )
    before = dict(tournament.matchpoints_by_pair())
    assert before

    hand = tournament.hands().first()
    assert hand is not None
    ns_pair = (hand.North, hand.South)

    director = hand.North
    director.is_director = True
    director.save()

    c = Client()
    c.force_login(director.user)
    response = c.post(
        reverse("app:director-adjust", kwargs={"pk": hand.pk}),
        {"ns_percent": "100", "ew_percent": "0", "reason": "证据不足，判给南北"},
    )
    assert response.status_code == 302

    adjustment = ScoreAdjustment.objects.get(hand=hand)
    assert adjustment.ns_percent == 100
    assert adjustment.ew_percent == 0
    assert adjustment.actor == director

    after = dict(tournament.matchpoints_by_pair())
    assert after[ns_pair] != before[ns_pair]
    assert after[ns_pair][1] > before[ns_pair][1]


@pytest.mark.django_db
def test_an_adjustment_is_validated(usual_setup: Hand) -> None:
    hand = usual_setup
    director = _director(hand)

    c = Client()
    c.force_login(director.user)
    response = c.post(
        reverse("app:director-adjust", kwargs={"pk": hand.pk}),
        {"ns_percent": "90", "ew_percent": "20", "reason": "手滑"},
    )
    assert response.status_code == 302
    assert not ScoreAdjustment.objects.filter(hand=hand).exists()


@pytest.mark.django_db
def test_a_law_template_supplies_percentages_reason_and_citation(
    usual_setup: Hand,
) -> None:
    hand = usual_setup
    director = _director(hand)
    c = Client()
    c.force_login(director.user)

    response = c.post(
        reverse("app:director-adjust", kwargs={"pk": hand.pk}),
        {"template": "unauthorized_information_ns", "reason": "南家承认看了同伴的表情"},
    )
    assert response.status_code == 302

    adjustment = ScoreAdjustment.objects.get(hand=hand)
    assert (adjustment.ns_percent, adjustment.ew_percent) == (60, 40)
    assert adjustment.law == "16B"
    assert "第 16 条" in adjustment.reason
    assert "南家承认" in adjustment.reason

    log = DirectorAction.objects.get(
        actor=director, kind=DirectorAction.KIND_ADJUST, hand=hand
    )
    assert "16B" in log.detail


@pytest.mark.django_db
def test_the_custom_template_still_uses_the_typed_percentages(usual_setup: Hand) -> None:
    hand = usual_setup
    director = _director(hand)
    c = Client()
    c.force_login(director.user)

    c.post(
        reverse("app:director-adjust", kwargs={"pk": hand.pk}),
        {
            "template": "custom",
            "ns_percent": "70",
            "ew_percent": "30",
            "reason": "别的原因",
        },
    )

    adjustment = ScoreAdjustment.objects.get(hand=hand)
    assert (adjustment.ns_percent, adjustment.ew_percent) == (70, 30)
    assert adjustment.law == ""
    assert adjustment.reason == "别的原因"


@pytest.mark.django_db
def test_the_dashboard_offers_the_law_templates(usual_setup: Hand) -> None:
    director = _director(usual_setup)
    c = Client()
    c.force_login(director.user)

    html = c.get(
        reverse("app:director-dashboard", kwargs={"pk": usual_setup.board.tournament.pk})
    ).content.decode()

    assert 'name="template"' in html
    assert "12C2" in html


@pytest.mark.django_db
def test_an_adjustment_can_be_cleared(usual_setup: Hand) -> None:
    hand = usual_setup
    director = _director(hand)
    ScoreAdjustment.objects.create(hand=hand, ns_percent=70, ew_percent=30, reason="测试")

    c = Client()
    c.force_login(director.user)
    response = c.post(
        reverse("app:director-adjust", kwargs={"pk": hand.pk}),
        {"action": "clear"},
    )
    assert response.status_code == 302
    assert not ScoreAdjustment.objects.filter(hand=hand).exists()
    assert DirectorAction.objects.filter(
        actor=director, kind=DirectorAction.KIND_CLEAR_ADJUSTMENT, hand=hand
    ).exists()


@pytest.mark.django_db
def test_pause_resume_and_adjust_are_all_logged(usual_setup: Hand) -> None:
    hand = usual_setup
    tournament = hand.board.tournament
    director = _director(hand)

    c = Client()
    c.force_login(director.user)

    assert c.post(reverse("app:director-pause", kwargs={"pk": tournament.pk})).status_code == 302
    assert c.post(reverse("app:director-resume", kwargs={"pk": tournament.pk})).status_code == 302
    c.post(
        reverse("app:director-adjust", kwargs={"pk": hand.pk}),
        {"ns_percent": "55", "ew_percent": "45", "reason": "判罚"},
    )

    kinds = set(
        DirectorAction.objects.filter(actor=director).values_list("kind", flat=True)
    )
    assert {
        DirectorAction.KIND_PAUSE,
        DirectorAction.KIND_RESUME,
        DirectorAction.KIND_ADJUST,
    } <= kinds
