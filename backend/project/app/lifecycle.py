"""Tournament state transitions: start it, finish it, or tear a room down.

This is the only module that changes a tournament's *lifecycle*.  Models keep the data
and the small queries; views decide who may ask (see ``app.permissions``) and then call
one of these functions.  Keeping the transitions here means the rules -- who waits for
another pair, what is deleted, what is kept -- sit in one readable place instead of
being spread through models and page code.

Every transition is claimed in the database (the ``completed_at is null`` UPDATE, the
unique hand constraints), so two clocks, or a clock and somebody's request, cannot both
"win": the loser does nothing.
"""

from __future__ import annotations

import datetime
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

import app.models
from app.models.signups import TournamentSignup
from app.models.tournament import WAY_DISTANT_PLAY_COMPLETION_DEADLINE

logger = logging.getLogger(__name__)

# How long a tournament that cannot start yet waits before the clock looks again.
# One pair is not a game, and no computer pair is invented to make one.
WAITING_FOR_OPPONENTS = datetime.timedelta(minutes=10)


def start_tournament(tour: app.models.Tournament, *, advance_bots: bool = True) -> None:
    """Turn a closed signup list into hands, or wait for another pair.

    Computer pairs are never invented to fill an empty chair: fewer than two pairs, or
    an odd number of them, is not a game, so the signup deadline moves out and the event
    waits for somebody to turn up.

    ``advance_bots=False`` is for a private room, which writes its own chosen seats into
    the fresh hands *before* any computer seat bids: a bid made from the old seating
    would otherwise be re-attributed to whoever moves into that seat.
    """
    with transaction.atomic():
        if tour.completed_at is not None:
            # A finished event keeps its record; never deal it new hands.
            logger.debug("'%s' is complete; not starting it", tour)
            return

        if tour.hands().exists():
            logger.debug("'%s' looks like it has hands already; bailing", tour)
            return

        # It expired without any signups -- just nuke it.
        if not TournamentSignup.objects.filter(tournament=tour).exists():
            logger.warning("'%s' has no signups; deleting it", tour)
            tour.delete()
            return

        pairs = list(tour.signed_up_pairs())
        if len(pairs) < 2 or len(pairs) % 2:
            tour.signup_deadline = timezone.now() + WAITING_FOR_OPPONENTS
            tour.save(update_fields=["signup_deadline"])
            # We are reopening signups, so the cached movement (if somebody's page
            # view built one) describes a field that no longer exists.
            tour.invalidate_movement_cache()
            logger.info("%s has %d pair(s); waiting for another pair", tour, len(pairs))
            return

        tour.create_hands_for_round(zb_round_number=0)
        assert tour.hands().count() == tour.get_movement().num_rounds, (
            f"Oy! {tour.hands().count()=} != {tour.get_movement().num_rounds=}"
        )

        if tour.play_completion_deadline == WAY_DISTANT_PLAY_COMPLETION_DEADLINE:
            tour.play_completion_deadline = tour.compute_play_completion_deadline()
            tour.save()

    if advance_bots and tour.players().filter(synthetic=False).exists():
        import app.practice

        try:
            app.practice.advance_bots_for_tournament(tour)
        except Exception:  # pragma: no cover - a bot bug must not kill the clock
            logger.exception("bots failed to start playing %s", tour)


def start_play(tour: app.models.Tournament) -> None:
    """Start a tournament whose signup deadline has passed; safe to call twice."""
    # No column to claim here: play_completion_deadline can't be computed until the
    # movement exists, which needs the hands.  So we let the database refuse the
    # duplicate -- Hand is unique on (board, table_display_number) -- and because
    # start_tournament is one transaction, the loser's work rolls back.
    try:
        start_tournament(tour)
    except IntegrityError:
        logger.info("%s: another clock created these hands first", tour)


def finish_tournament(
    tour: app.models.Tournament,
    *,
    reason: str,
    completed_at: datetime.datetime | None = None,
) -> None:
    """Stamp a tournament complete, abandon the hands in flight, drop its signups.

    The competition row and the boards already played stay: a match keeps its record.
    The play-completion deadline passes its deadline as ``completed_at``; somebody
    walking out passes ``None``, and it finishes now.
    """
    with transaction.atomic():
        # The claim and the mutual exclusion are the same statement: this UPDATE holds
        # the row until we commit, so a second process blocks here, then matches zero
        # rows and leaves.  No advisory lock required.
        if not app.models.Tournament.objects.filter(pk=tour.pk, completed_at__isnull=True).update(
            completed_at=completed_at or timezone.now()
        ):
            logger.debug("%s: another process finished this one first", tour)
            return

        # Each hand's TABLE event comes from app.broadcast.broadcast_after_hand_change,
        # driven by the abandoned_because UPDATE these abandonments produce (see
        # docs/README.listen-notify.md).
        tour.abandon_all_hands(reason=reason)

        # A finished tournament's signups are dead weight; they would otherwise block
        # those players' next signup (TournamentSignup.player is OneToOne).
        TournamentSignup.objects.filter(tournament=tour).delete()


def delete_room(tour: app.models.Tournament) -> None:
    """Delete a private room and everything in it.

    Safe for the people at the table: ``Player.current_hand`` is SET_NULL, so deleting
    the hands clears their seat pointers instead of taking their accounts with them.
    """
    with transaction.atomic():
        tour.delete()
