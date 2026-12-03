"""个人统计：打过多少副、参加了几场、每场的比赛分。

只统计**已完成**的比赛：没打完的比赛没有最终名次，算进去只会误导。
老比赛（没有分组、没有轮转）拿不到比赛分，结果里 `percent` 是 None。
"""

from __future__ import annotations

import dataclasses
import logging
import math

import app.models

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class TournamentResult:
    tournament: app.models.Tournament
    percent: float | None


@dataclasses.dataclass(frozen=True)
class PlayerStats:
    hands_played: int
    tournaments_played: int
    results: tuple[TournamentResult, ...]
    average_percent: float | None
    best_percent: float | None


def _percent_for(tournament: app.models.Tournament, player: app.models.Player) -> float | None:
    """This player's matchpoint percentage in `tournament`, or None if it has none."""
    try:
        by_pair = tournament.matchpoints_by_pair()
    except Exception:
        logger.debug("Could not score %s for %s", tournament, player, exc_info=True)
        return None

    for pair, (_matchpoints, percent) in by_pair.items():
        if any(member.pk == player.pk for member in pair):
            if isinstance(percent, float) and math.isnan(percent):
                return None
            return float(percent)
    return None


def stats_for(player: app.models.Player) -> PlayerStats:
    hands = player.hands_played.filter(is_complete=True).select_related(
        "board__tournament"
    )
    tournament_pks = {hand.board.tournament_id for hand in hands}

    results: list[TournamentResult] = []
    for tournament in (
        app.models.Tournament.objects.filter(
            pk__in=tournament_pks, completed_at__isnull=False
        )
        .order_by("-display_number")
        .distinct()
    ):
        results.append(
            TournamentResult(
                tournament=tournament,
                percent=_percent_for(tournament, player),
            )
        )

    percentages = [r.percent for r in results if r.percent is not None]

    return PlayerStats(
        hands_played=hands.count(),
        tournaments_played=len(results),
        results=tuple(results),
        average_percent=(
            round(sum(percentages) / len(percentages), 1) if percentages else None
        ),
        best_percent=round(max(percentages), 1) if percentages else None,
    )
