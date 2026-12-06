"""Honour tournament deadlines, and let the computer seats move.

Signups close and play completes at wall-clock times, so something has to be watching
the clock. That used to be a `request_finished` signal receiver, which meant deadlines
were honoured only as often as somebody sent an HTTP request; see
`app.models.tournament.advance_expired_tournaments` for why that was worse than it
sounds.

Bots need a heartbeat for a different reason: a computer seat has no page to click, so
without somebody looking it up every few seconds, a hand where it is the bot's turn
simply stops. (The `ai_bot` poller would do this too, but it is disabled in favour of
answering inline on the human's own action.)

The game does not advance without this process running.
"""

from __future__ import annotations

import logging
import time

import app.models
from app.bot_driver import advance_due_bots
from app.models.tournament import advance_expired_tournaments
from django.core.management.base import BaseCommand
from django.utils import timezone

logger = logging.getLogger(__name__)

# How often to look for a bot that owes us a call or a card, while anybody is playing.
# Hand-sized: slow enough to be invisible in `top`, fast enough that a table run by two
# humans and two bots does not feel stuck.
BOT_TICK_SECONDS = 3.0


class Command(BaseCommand):
    help = "Watch for tournament deadlines and let the bots move.  Runs until killed."

    def handle(self, *_args, **_options) -> None:
        logger.info("Tournament clock starting")

        while True:
            wake_at = advance_expired_tournaments()
            moved = advance_due_bots()
            if moved:
                logger.debug("Bots made %d move(s)", moved)

            seconds = max(0.0, (wake_at - timezone.now()).total_seconds())
            if app.models.Tournament.objects.incompletes().exists():
                # Somebody is playing, so come back shortly even if no deadline is due:
                # a bot's turn is not a deadline, and nothing else wakes us for it.
                seconds = min(seconds, BOT_TICK_SECONDS)

            logger.info("Next deadline at %s; sleeping %.1fs", wake_at.isoformat(), seconds)
            time.sleep(seconds)