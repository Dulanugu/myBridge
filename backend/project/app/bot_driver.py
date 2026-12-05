"""Let the bots move without a human clicking first.

`app.practice.advance_bots_for_tournament` already moves computer seats, but until now
only two things called it: a human's own call/play (`_kick_bots` in views/hand.py), and
the separate `ai_bot` poller.  In this deployment the poller is deliberately off (see
docker-compose.override.yaml: the web process answers inline, so a second poller would
just race it), which leaves a hole: if it is the bot's turn, nobody has anything to
click, so nothing happens and the table sits there.

The clock calls `advance_due_bots` on every tick, so a bot's turn takes a few seconds
rather than waiting for the next human action.
"""

from __future__ import annotations

import logging

import app.models
import app.practice

logger = logging.getLogger(__name__)


def advance_due_bots(*, limit: int = 20) -> int:
    """Advance every tournament that is waiting on a computer. Returns moves made."""
    moved = 0

    for tournament in (
        app.models.Tournament.objects.incompletes()
        .filter(paused_at__isnull=True)
        .order_by("pk")[:limit]
    ):
        if not tournament.hands().filter(
            is_complete=False, abandoned_because__isnull=True
        ).exists():
            continue

        try:
            moved += app.practice.advance_bots_for_tournament(tournament)
        except Exception:  # a bot that cannot decide must not stop the clock
            logger.exception("advance_due_bots: %s blew up", tournament)

    return moved
