from __future__ import annotations

import collections
import datetime
import logging
import operator
import secrets
from typing import TYPE_CHECKING, Literal

from django.contrib import admin
from django.core.cache import cache
from django.db import IntegrityError, models, transaction
from django.utils import timezone

import app.models
import app.models.common
import app.utils.movements
import app.utils.scoring
import app.zh
from app.models.signups import TournamentSignup
from app.models.types import PK
from app.models.utils import assert_type
from app.rules import BrokenDownScore

if TYPE_CHECKING:
    from collections.abc import Generator

    from django.db.models.manager import RelatedManager

    from app.models import Hand, Player


logger = logging.getLogger(__name__)


class TournamentSignupError(Exception):
    pass


class PlayerNotSeatedError(TournamentSignupError):
    pass


class PlayerNeedsPartnerError(TournamentSignupError):
    pass


class NotOpenForSignupError(TournamentSignupError):
    pass


class DirectorCannotPlayError(TournamentSignupError):
    """裁判不参赛：这个角色在场边执法，不坐到桌子上去。"""


class NoPairs(Exception):
    pass


WAY_DISTANT_PLAY_COMPLETION_DEADLINE = datetime.datetime.max.replace(tzinfo=datetime.UTC)

# How long a tournament that cannot start yet waits before the clock looks again.
# One pair is not a game, and no computer pair is invented to make one.
WAITING_FOR_OPPONENTS = datetime.timedelta(minutes=10)

# 房间邀请码。去掉了容易看错的 0/O、1/I，只有 32 个字符。
ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ROOM_CODE_LENGTH = 6

# 私人房间不会自动开赛，等房主点“开赛”。这个期限只是兜底，免得房间永远挂着。
PRIVATE_ROOM_SIGNUP_WINDOW = datetime.timedelta(days=365)


def new_room_code() -> str:
    return "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(ROOM_CODE_LENGTH))


def _do_signup_expired_stuff(tour: "Tournament", *, advance_bots: bool = True) -> None:
    """Turn a closed signup list into hands.

    `advance_bots=False` is for a private room that wants to write its own chosen
    seats into the fresh hands *before* any computer seat bids: a bid made from the
    old seating would otherwise be re-attributed to whoever moves into that seat.
    """
    with transaction.atomic():
        if tour.hands().exists():
            logger.debug("'%s' looks like it has hands already; bailing", tour)
            return

        # It expired without any signups -- just nuke it
        if not TournamentSignup.objects.filter(tournament=tour).exists():
            logger.warning("'%s' has no signups; deleting it", tour)
            tour.delete()
            return

        pairs = list(tour.signed_up_pairs())
        if len(pairs) < 2 or len(pairs) % 2:
            # Nobody invents computer pairs to fill an empty chair.  One pair, or an
            # odd number of them, is not a game: wait for another pair rather than
            # leave the tournament half-started with a phantom at the table.
            tour.signup_deadline = timezone.now() + WAITING_FOR_OPPONENTS
            tour.save(update_fields=["signup_deadline"])
            logger.info("%s has %d pair(s); waiting for another pair", tour, len(pairs))
            return

        tour.create_hands_for_round(zb_round_number=0)
        assert tour.hands().count() == tour.get_movement().num_rounds, (
            f"Oy! {tour.hands().count()=} != {tour.get_movement().num_rounds=}"
        )

        if tour.play_completion_deadline == WAY_DISTANT_PLAY_COMPLETION_DEADLINE:
            tour.play_completion_deadline = tour.compute_play_completion_deadline()
            tour.save()

    # The seat on turn in the first hand may be a computer, and there is no human
    # action to trigger its move: without this the whole tournament sits there
    # waiting for a bid that will never come.
    # Only if a human is in the event.  An all-computer event needs nobody to wait
    # on it (and tests create plenty of those); a human's event must not sit there
    # while the seat on turn happens to be a computer.
    if advance_bots and tour.players().filter(synthetic=False).exists():
        import app.practice

        try:
            app.practice.advance_bots_for_tournament(tour)
        except Exception:  # pragma: no cover - a bot bug must not kill the clock
            logger.exception("bots failed to start playing %s", tour)


# How long we're willing to sleep when no deadline is pending.  The ceiling is what
# covers a tournament created after we worked out when to wake up.
WAKE_AT_LEAST_EVERY = datetime.timedelta(seconds=30)

# 一场没人打的比赛要"很久"到什么程度才当成垃圾清掉。留一天，是为了不和
# `_start_play`（报名截止就发牌）抢同一场。
FORGOTTEN_TOURNAMENT_AFTER = datetime.timedelta(days=1)


def abandon_stale_hands(*, now: datetime.datetime | None = None) -> int:
    """Get everybody up from hands nobody has touched in a while.

    Returns how many hands were abandoned.  Called by the tournament clock, so a table
    that was empty all along frees its seats on its own instead of waiting for one of
    the four players to come back and click 「离开牌桌」 -- which is the one thing
    somebody who closed their browser is never going to do.

    Abandoning goes through `Player.abandon_my_hand`, the same door the button uses, so
    the round bookkeeping and the "boards this table will not play" credit come out
    identical.
    """
    from .hand import STALE_HAND_AFTER
    from .hand import attribute_names as hand_attribute_names

    now = now or timezone.now()
    cutoff = now - STALE_HAND_AFTER

    abandoned = 0
    stale = list(
        app.models.Hand.objects.filter(
            is_complete=False,
            abandoned_because__isnull=True,
            last_action_time__lt=cutoff,
        ).select_related("board", "board__tournament", *hand_attribute_names)
    )
    for hand in stale:
        seats = [getattr(hand, direction) for direction in hand_attribute_names]
        starter = next((p for p in seats if p is not None), None)
        if starter is None:
            continue

        tournament = hand.board.tournament
        is_practice = hand.board.group == app.models.common.PRACTICE_BOARD_GROUP
        logger.info("%s: 长时间无人出牌，自动离桌（%s）", hand, starter)
        starter.abandon_my_hand(
            reason="长时间无人出牌，自动离桌",
            # A practice round has no movement, and advancing one would invent a round
            # nobody is going to play.
            advance_round=not is_practice,
        )
        abandoned += 1

        if not is_practice:
            # If that was the last unsettled hand the tournament is over, and completing
            # it is what finally drops the signups and any remaining seats.
            tournament.refresh_from_db()
            tournament.maybe_complete()

    return abandoned


def close_forgotten_tournaments(*, now: datetime.datetime | None = None) -> dict[str, int]:
    """Tidy up events nobody is playing any more.

    三种情况，都在这里收尾：

    * 所有牌都结束（打完或作废）了 -> `maybe_complete()`。这是正常收尾路径，平时
      由最后一副牌触发；但时钟停过（比如整台机器重启）就会漏掉一批，于是它们一直
      挂在"进行中"。
    * 从来没开打、报名截止都很久以前、而且连报名记录都没有 -> 直接删掉。练习桌以前
      每局都建一场 Tournament，机器重启后这些空壳会攒一堆。
    * 练习局（`is_practice`）里牌全结束了 -> 同样 `maybe_complete()`，别再当比赛挂着。

    `FORGOTTEN_TOURNAMENT_AFTER` 是"很久"的定义：只有报名截止过去这么久的空壳才删，
    免得和 `_start_play`（报名截止就开打）抢同一场。
    """
    now = now or timezone.now()
    forgotten = now - FORGOTTEN_TOURNAMENT_AFTER

    completed = 0
    deleted = 0

    for tour in Tournament.objects.incompletes().order_by("pk"):
        hands = tour.hands()
        if hands.filter(is_complete=False, abandoned_because__isnull=True).exists():
            # 还有人在打（或者在等人打），别动它。
            continue

        if hands.exists():
            tour.refresh_from_db()
            if not tour.is_complete:
                tour.maybe_complete()
                completed += 1
            continue

        # 一副牌都没发：练习桌的空壳，或者报名到期却一个人没报的比赛。
        if not tour.signup_deadline_has_passed():
            continue
        if tour.signup_deadline is not None and tour.signup_deadline > forgotten:
            continue

        if TournamentSignup.objects.filter(tournament=tour).exists():
            # 有人报过名但一直没开打：收尾掉，别永远挂"进行中"。
            tour.refresh_from_db()
            if not tour.is_complete:
                tour.completed_at = now
                tour.save()
                completed += 1
            continue

        logger.info("%s: 从来没人打过，删掉这个空壳", tour)
        tour.delete()
        deleted += 1

    return {"completed": completed, "deleted": deleted}


def release_stale_seat_pointers() -> int:
    """放掉指着"已经结束/作废的牌"的座位。

    `Player.current_hand` 是冗余字段，正常情况下打完一副、整场结算时会被清掉。但
    只要有一条路径漏了（比如整场结算前机器重启），这个玩家就永远算"坐在牌桌上"：
    报名 403、机器人看着像"在用"、机器人池也就永远不释放。这里做一次自愈。
    """
    return (
        app.models.Player.objects.filter(current_hand__isnull=False)
        .filter(
            models.Q(current_hand__is_complete=True)
            | models.Q(current_hand__abandoned_because__isnull=False)
        )
        .update(current_hand=None, random_state=None)
    )


def release_idle_robot_pairs() -> int:
    """拆开"只为给某场比赛凑人数"、而现在谁都不需要的机器人搭档对。

    合成玩家是成对签进比赛的（`create_synths_for`），比赛结束、签注删掉以后这对
    搭档关系还留着，于是 `get_or_create_synthetic` 永远看不到它们（它只拣没有搭档
    的），机器人池子就只涨不减。把没用的拆开，让它们回到池子里等下一场。

    有牌局记录的不删（`Hand` 的座位外键是 CASCADE，删了会把牌局一起带走），只是
    不再占着"搭档"这个位置。
    """
    dissolved = 0
    candidates = (
        app.models.Player.objects.filter(
            synthetic=True,
            partner__synthetic=True,
            current_hand__isnull=True,
        )
        .select_related("partner")
        .order_by("pk")
    )

    for player in candidates:
        partner = player.partner
        if partner is None or partner.pk < player.pk:
            continue  # 每对只处理一次

        pair = (player, partner)
        if TournamentSignup.objects.filter(
            player__in=pair, tournament__completed_at__isnull=True
        ).exists():
            continue
        if RoomSeat.objects.filter(
            player__in=pair, tournament__completed_at__isnull=True
        ).exists():
            continue

        logger.info("%s 和 %s 不再需要凑数了，拆开回到池子里", player, partner)
        app.models.Player.objects.filter(pk__in=[player.pk, partner.pk]).update(partner=None)
        dissolved += 1

    return dissolved


def advance_expired_tournaments() -> datetime.datetime:
    """Apply every tournament deadline that has passed; return when to look again.

    The `tournament_clock` management command calls this in a loop.  It used to run at
    the end of every HTTP request, throttled to once a minute, which meant deadlines
    were honoured only as often as somebody happened to send a request -- in production
    that was Prometheus scraping /metrics, which is a strange thing for the rules of the
    game to depend on.

    Running this twice, or in two processes at once, is safe: each transition is claimed
    in the database rather than checked in Python.
    """
    for tour in Tournament.objects.incompletes().filter(
        signup_deadline__isnull=False, paused_at__isnull=True
    ):
        try:
            if tour.play_completion_deadline_has_passed():
                _finish_play(tour)
            elif tour.signup_deadline_has_passed():
                _start_play(tour)
        except Exception:
            # One broken event (a stale signup, a player parked at an old hand)
            # must not take the clock loop down for every other event.
            logger.exception("could not advance %s", tour)

    # Before deciding when to look again: a hand nobody has touched for half an hour
    # holds four seats, and those seats block signups for unrelated tournaments.
    abandon_stale_hands()
    # 时钟停过就会漏掉一批"所有牌都打完了但没结算"的比赛，它们会永远挂在"进行中"。
    close_forgotten_tournaments()
    # 座位指针自愈：牌早就结束了，人还"坐"在上面（报名会 403，机器人也放不出来）。
    release_stale_seat_pointers()
    # 比赛结束了，为它凑数的机器人搭档关系就该拆掉，回到池子里等下一场。
    release_idle_robot_pairs()

    return _next_deadline_after(timezone.now())


def _finish_play(tour: Tournament) -> None:
    """Abandon whatever is still in progress, and tell the tables about it."""
    with transaction.atomic():
        # The claim and the mutual exclusion are the same statement: this UPDATE holds
        # the row until we commit, so a second clock blocks here, then matches zero rows
        # and leaves.  No advisory lock required.
        deadline = tour.play_completion_deadline
        if not Tournament.objects.filter(pk=tour.pk, completed_at__isnull=True).update(
            completed_at=deadline
        ):
            logger.debug("%s: another clock completed this one first", tour)
            return

        deadline_str = deadline.isoformat()
        # Each hand's play-completion-deadline TABLE event now comes from
        # app.broadcast.broadcast_after_hand_change, driven by the abandoned_because
        # UPDATE these abandonments produce (see docs/README.listen-notify.md).
        tour.abandon_all_hands(reason=f"play completion deadline ({deadline_str}) has passed")

        # A finished tournament's signups are dead weight; drop them here too, the
        # way Tournament.save does on the normal (all-hands-played) completion path.
        # Otherwise a player is left signed up for a completed tournament
        # (TournamentSignup.player is OneToOne), which blocks their next signup.
        TournamentSignup.objects.filter(tournament=tour).delete()


def _start_play(tour: Tournament) -> None:
    """Turn a closed signup list into hands."""
    # No column to claim here: play_completion_deadline can't be computed until the
    # movement exists, which needs the hands.  So we let the database refuse the
    # duplicate -- Hand is unique on (board, table_display_number) -- and because
    # _do_signup_expired_stuff is one transaction, the loser's work rolls back.
    try:
        _do_signup_expired_stuff(tour)
    except IntegrityError:
        logger.info("%s: another clock created these hands first", tour)


def end_and_settle(tour: "Tournament", *, reason: str) -> None:
    """End the event now and settle it on the boards already played.

    The competition row and its played boards stay: a match keeps its record.  Hands
    still in flight are abandoned, seats are released, and `completed_at` is stamped so
    the final standings cover exactly what was played.
    """
    with transaction.atomic():
        if not Tournament.objects.filter(pk=tour.pk, completed_at__isnull=True).update(
            completed_at=timezone.now()
        ):
            return

        tour.abandon_all_hands(reason=reason)
        # Same as the deadline path: a completed event's signups are dead weight, and
        # they would otherwise block those players' next signup (player is OneToOne).
        TournamentSignup.objects.filter(tournament=tour).delete()


def delete_room(tour: "Tournament") -> None:
    """Delete a private room and everything in it, without taking accounts with it.

    `Player.current_hand` cascades when a Hand is deleted, so everyone is lifted out
    of the room's hands before the rows go.
    """
    with transaction.atomic():
        tour.abandon_all_hands(reason="房间结束")
        TournamentSignup.objects.filter(tournament=tour).delete()
        tour.delete()


def _next_deadline_after(now: datetime.datetime) -> datetime.datetime:
    """The soonest deadline we still owe, or a ceiling if there isn't one."""
    incompletes = Tournament.objects.incompletes()

    candidates = [
        incompletes.filter(signup_deadline__gt=now).aggregate(
            soonest=models.Min("signup_deadline")
        )["soonest"],
        incompletes.filter(play_completion_deadline__gt=now)
        .exclude(play_completion_deadline=WAY_DISTANT_PLAY_COMPLETION_DEADLINE)
        .aggregate(soonest=models.Min("play_completion_deadline"))["soonest"],
    ]

    return min(
        [d for d in candidates if d is not None] + [now + WAKE_AT_LEAST_EVERY],
    )


class TournamentStatus:
    pass


class Complete(TournamentStatus):
    pass


class Running(TournamentStatus):
    pass


class OpenForSignup(TournamentStatus):
    pass


# Hopefully our tournament won't be in the state for more than a millisecond
class ComputingPlayCompletionDeadline(TournamentStatus):
    pass


class TournamentManager(models.Manager):
    def create(self, *args, **kwargs) -> Tournament:
        kwargs = kwargs.copy()
        with transaction.atomic():
            if ("display_number") not in kwargs:
                max_ = self.aggregate(models.Max("display_number"))["display_number__max"] or 0
                kwargs["display_number"] = max_ + 1

            now = timezone.now()
            kwargs.setdefault("signup_deadline", now + datetime.timedelta(seconds=300))

            if "play_completion_deadline" in kwargs:
                import os

                assert os.environ.get("PYTEST_VERSION") is not None, (
                    "Uh oh, some non-test code is trying to set the play_completion_deadline on a new tournament"
                )

            rv: Tournament = super().create(*args, **kwargs)
            logger.debug("Just created %s", rv)
            logger.debug(
                "Now it's %s; signup_deadline is %s; play_completion_deadline is %s",
                now,
                rv.signup_deadline,
                rv.play_completion_deadline,
            )
            return rv

    def open_for_signups(self) -> models.QuerySet:
        """Public tournaments only: private rooms are joined by invite code."""
        return self.incompletes().filter(
            is_private=False, signup_deadline__gte=timezone.now()
        )

    def create_private_room(self, **kwargs) -> Tournament:
        """A room a small group starts by hand, instead of on a deadline.

        Private rooms never appear in the lobby or in the "new tournament" flow;
        they are found by invite code.  They keep a far-away signup deadline so
        the clock doesn't start them (and fill them with bots) while people are
        still arriving; `room_start_view` starts them explicitly.
        """
        kwargs.setdefault(
            "signup_deadline", timezone.now() + PRIVATE_ROOM_SIGNUP_WINDOW
        )
        kwargs.setdefault("boards_per_round_per_table", 4)
        kwargs.setdefault("total_boards_per_pair", kwargs["boards_per_round_per_table"])
        wanted_code = kwargs.pop("join_code", None)
        with transaction.atomic():
            if wanted_code is not None:
                if self.filter(join_code=wanted_code).exists():
                    msg = f"Room code {wanted_code} is already taken"
                    raise ValueError(msg)
                return self.create(is_private=True, join_code=wanted_code, **kwargs)

            for _ in range(20):
                code = new_room_code()
                if not self.filter(join_code=code).exists():
                    rv = self.create(is_private=True, join_code=code, **kwargs)
                    logger.info("Created private room %s (%s)", code, rv)
                    return rv
        msg = "Could not find an unused room code; something is very wrong"
        raise RuntimeError(msg)

    def get_or_create_tournament_open_for_signups(
        self, **creation_kwargs
    ) -> tuple[Tournament, bool]:
        with transaction.atomic():
            now = timezone.now()
            incomplete_and_open_tournaments_qs = self.incompletes().filter(
                models.Q(signup_deadline__gte=now), is_private=False
            )

            logger.debug(f"{now=} {incomplete_and_open_tournaments_qs=}")
            if not incomplete_and_open_tournaments_qs.exists():
                logger.debug(
                    "No tournament exists that is incomplete, and open for signup through %s, so we will create a new one",
                    now,
                )
                new_tournament = self.create(**creation_kwargs)
                logger.debug("... namely '%s'", new_tournament)
                return new_tournament, True

            first_incomplete: Tournament | None = incomplete_and_open_tournaments_qs.order_by(
                "signup_deadline"
            ).first()
            logger.debug(
                "An incomplete tournament (%s) exists, so we didn't need to create a new one",
                first_incomplete,
            )

            assert first_incomplete is not None

            logger.debug(
                f"An incomplete tournament (#{first_incomplete.display_number}) already exists; no need to create a new one",
            )
            return first_incomplete, False

    def incompletes(self) -> models.QuerySet:
        return self.filter(completed_at__isnull=True)


class Tournament(models.Model):
    if TYPE_CHECKING:
        from app.models.board import Board

        board_set = RelatedManager["Board"]()

    boards_per_round_per_table = models.PositiveSmallIntegerField(default=3)

    first_board_number = models.PositiveSmallIntegerField(
        default=1,
        db_comment="The number of the first board dealt in this event; boards run first..first+N-1",
    )

    board_deals = models.JSONField(
        null=True,
        blank=True,
        db_comment="The pre-dealt boards this event was created with, frozen so later pool edits cannot change it",
    )

    total_boards_per_pair = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        db_comment="How many boards each pair plays in total before the event is over; null means the movement decides",
    )

    completed_at = models.DateTimeField(null=True, blank=True)

    room_owner = models.ForeignKey(
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="owned_rooms",
        db_comment="For a private room: the player who created it, and the only one who may set the board count",
    )
    is_private = models.BooleanField(
        default=False,
        db_comment="Private rooms are joined by invite code and never listed publicly.",
    )
    join_code = models.CharField(
        max_length=12,
        unique=True,
        null=True,
        blank=True,
        db_comment="Invite code for a private room; NULL for public tournaments.",
    )

    display_number = models.SmallIntegerField(unique=True)

    name = models.CharField(
        max_length=80,
        blank=True,
        db_comment="Optional event name, e.g. 周三晚双人赛; falls back to 第 N 场",
    )

    created_by = models.ForeignKey(
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tournaments_i_created",
        db_comment="Who created this public tournament; may delete it while it has no hands",
    )

    signup_deadline = models.DateTimeField()
    play_completion_deadline = models.DateTimeField(
        default=WAY_DISTANT_PLAY_COMPLETION_DEADLINE,
        db_comment='"a billion years from now" means we don\'t yet know how many players we have, hence cannot compute a movement',
    )  # type: ignore[call-overload]

    tempo_seconds = models.FloatField(
        db_comment="Time, in seconds, that the bot will wait before making a call or play",
        default=1.0,
    )

    auto_play_after_seconds = models.FloatField(
        db_comment=(
            "How long an offline player gets before the bot plays their turn. "
            "0 disables automatic play."
        ),
        default=120.0,
    )

    paused_at = models.DateTimeField(
        null=True,
        blank=True,
        db_comment="When a director paused play, or NULL while the tournament runs",
    )

    kibitz_delay_seconds = models.PositiveSmallIntegerField(
        default=30,
        db_comment=(
            "Spectators see a hand as of this many seconds ago; 0 shows it live. "
            "Players at the table and directors are never delayed.  The default is "
            "non-zero because a delay of zero means nobody may watch a table that is "
            "still going to play this board."
        ),
    )

    practice_difficulty = models.CharField(
        choices=[("easy", "简单"), ("normal", "普通")],
        db_comment="Only meaningful on practice tables; easy plays the lowest legal card.",
        default="easy",
        max_length=10,
    )

    # 练习桌每一局也建一个 Tournament（复用发牌/叫牌那套），但它不是比赛：列表里
    # 不该出现，清理时也该按"练习局"处理。以前靠 boards 的 group 反推，列表页要多
    # 一次 join；加个字段最省事。
    is_practice = models.BooleanField(
        default=False,
        db_comment="Dealt by the practice table, not a real tournament.",
    )

    objects = TournamentManager()

    @property
    def is_complete(self) -> bool:
        return self.completed_at is not None

    @property
    def is_paused(self) -> bool:
        return self.paused_at is not None

    def pause(self) -> bool:
        """Freeze play. Returns False if it was already paused or already over."""
        with transaction.atomic():
            claimed = Tournament.objects.filter(
                pk=self.pk,
                completed_at__isnull=True,
                paused_at__isnull=True,
            ).update(paused_at=timezone.now())
            self.refresh_from_db(fields=["paused_at"])
            return bool(claimed)

    def resume(self) -> bool:
        """Unfreeze play, pushing the play deadline out by however long it was paused."""
        with transaction.atomic():
            tour = Tournament.objects.select_for_update().get(pk=self.pk)
            if tour.paused_at is None:
                return False

            paused_for = timezone.now() - tour.paused_at
            if tour.play_completion_deadline is not None:
                tour.play_completion_deadline += paused_for
            tour.paused_at = None
            tour.save(update_fields=["play_completion_deadline", "paused_at"])

        self.refresh_from_db()
        return True

    def matchpoints_by_pair(
        self,
    ) -> dict[tuple[app.models.player.Player, app.models.player.Player], tuple[float, float]]:
        # Convert the final score, which might be zero, into a dict of kwargs
        def consistent_score(fs: BrokenDownScore | Literal[0]) -> dict[str, int]:
            if fs == 0:
                return {"ns_raw_score": 0, "ew_raw_score": 0}
            return {"ns_raw_score": fs.north_south_points, "ew_raw_score": fs.east_west_points}

        def enriched(qs: models.QuerySet) -> models.QuerySet:
            return (
                qs.select_related(*app.models.common.attribute_names)
                .select_related("board")
                .select_related(*[f"{d}__user" for d in app.models.common.attribute_names])
            )

        director_adjustments = {
            a.hand_id: a
            for a in app.models.ScoreAdjustment.objects.filter(
                hand__board__tournament=self
            ).select_related("hand")
        }

        def adjusted_by_director(hand: Hand) -> app.utils.scoring.AdjustedHand:
            adjustment = director_adjustments[hand.pk]
            return app.utils.scoring.AdjustedHand(
                ns_id=(hand.North, hand.South),
                ew_id=(hand.East, hand.West),
                board_id=hand.board.pk,
                ns_fraction=adjustment.ns_fraction,
                ew_fraction=adjustment.ew_fraction,
            )

        complete_hands = list(
            enriched(self.hands().filter(abandoned_because__isnull=True, is_complete=True))
        )

        hands = [
            app.utils.scoring.Hand(
                ns_id=(h.North, h.South),
                ew_id=(h.East, h.West),
                board_id=h.board.pk,
                **consistent_score(h.final_score()),
            )
            for h in complete_hands
            if h.pk not in director_adjustments
        ]

        withdrawn = app.models.TournamentWithdrawal.objects.pks_withdrawn_from(self)
        adjustments = [
            adjusted_by_director(h)
            if h.pk in director_adjustments
            else self._adjusted_score_for(h, withdrawn=withdrawn)
            for h in enriched(self.hands().filter(abandoned_because__isnull=False))
        ]
        # A hand that was played still counts as a board a pair were due to play, so
        # its director-awarded score belongs in the same list.
        adjustments += [
            adjusted_by_director(h)
            for h in complete_hands
            if h.pk in director_adjustments
        ]

        scorer = app.utils.scoring.Scorer(hands=hands, adjustments=adjustments)
        # Return Player objects, not HTML strings
        return scorer.matchpoints_by_pairs()

    def _adjusted_score_for(
        self, hand: Hand, *, withdrawn: set[int]
    ) -> app.utils.scoring.AdjustedHand:
        """Apportion Law 12's artificial score for a board that yielded no result.

        A pair who walked out are directly at fault and get average minus; whoever they
        were down to play are in no way at fault and get average plus.  When neither pair
        withdrew -- the play-completion deadline ran out on a table that was still going,
        say -- we hold both partly at fault and give each of them average.
        """
        ns_walked_out = any(p.pk in withdrawn for p in (hand.North, hand.South))
        ew_walked_out = any(p.pk in withdrawn for p in (hand.East, hand.West))

        if not (ns_walked_out or ew_walked_out):
            ns_fraction = ew_fraction = app.utils.scoring.PARTLY_AT_FAULT
        else:
            ns_fraction = (
                app.utils.scoring.AT_FAULT if ns_walked_out else app.utils.scoring.NOT_AT_FAULT
            )
            ew_fraction = (
                app.utils.scoring.AT_FAULT if ew_walked_out else app.utils.scoring.NOT_AT_FAULT
            )

        return app.utils.scoring.AdjustedHand(
            ns_id=(hand.North, hand.South),
            ew_id=(hand.East, hand.West),
            board_id=hand.board.pk,
            ns_fraction=ns_fraction,
            ew_fraction=ew_fraction,
        )

    def players(self) -> models.QuerySet:
        hands = self.hands()
        expression = models.Q(pk__in=hands.values("North"))
        expression |= models.Q(pk__in=hands.values("East"))
        expression |= models.Q(pk__in=hands.values("South"))
        expression |= models.Q(pk__in=hands.values("West"))
        return app.models.Player.objects.filter(expression).distinct()

    def compute_play_completion_deadline(self) -> datetime.datetime:
        # Compute the play deadline from

        # - the signup deadline

        # - 7.5 minutes per hand (https://web2.acbl.org/documentlibrary/clubs/cdHandbook.pdf says "The guideline for
        # - ACBL events is 15 minutes per two boards.")

        # - the number of boards any individual will play -- namely, the number of rounds times the number of boards per
        # - round.

        mvmt = self.get_movement()
        return (
            self.signup_deadline
            + mvmt.num_rounds
            * mvmt.boards_per_round_per_table
            * datetime.timedelta(seconds=450)  # 7.5 minutes
        )

    def check_consistency(self) -> None:
        """
        See if we have all the boards called for by our movement.
        This might not be the case if we were created from an old json Django fixture.
        """
        mvmt = self.get_movement()
        expected = mvmt.boards_per_round_per_table * len(mvmt.table_settings_by_zb_table_number)
        assert self.board_set.count() == expected, (
            f"Expected {mvmt.boards_per_round_per_table=} * {len(mvmt.table_settings_by_zb_table_number)=} => {expected} boards, but got {self.board_set.count()}"
        )

        for b in self.board_set.all():
            assert b.group is not None, f"Hey! {b=} ain't got no group"

    def the_round_just_ended(self) -> int | None:
        """How many rounds are behind us, if the latest one is over; otherwise None.

        A hand is *settled* when nobody can act on it any more: either it was played to
        the end (`is_complete`) or somebody gave up on it (`abandoned_because`).  A table
        is done with a round once it has settled every board in that round's group -- or
        as soon as one of its hands is abandoned, since an abandoned table deals itself
        no further boards.  The round is over when every table is done with it.

        Counting settled hands against the total the movement calls for does not work,
        precisely because an abandoned table stops short: the count never reaches the
        total.  That is what used to freeze every table in the tournament when a single
        pair walked out (TODO.txt, the Splitsville item).
        """
        hands = list(self.hands().select_related("board"))
        if not hands:
            return None

        zb_round_number = max(app.utils.movements._zb_round_number(h.board.group) for h in hands)

        if not self._round_is_over(zb_round_number=zb_round_number, hands=hands):
            return None

        return zb_round_number + 1

    def _round_is_over(self, *, zb_round_number: int, hands: list[Hand]) -> bool:
        mvmt = self.get_movement()
        group = app.utils.movements._group_letter(zb_round_number)

        hands_by_table: dict[int | None, list[Hand]] = collections.defaultdict(list)
        for h in hands:
            if h.board.group == group:
                hands_by_table[h.table_display_number].append(h)

        # A table with no hand in this group hasn't started the round yet.
        if len(hands_by_table) < len(mvmt.table_settings_by_zb_table_number):
            return False

        for table_hands in hands_by_table.values():
            if any(h.is_abandoned for h in table_hands):
                continue
            if sum(1 for h in table_hands if h.is_complete) < mvmt.boards_per_round_per_table:
                return False

        return True

    def record_boards_this_table_will_not_play(self, *, hand: Hand) -> None:
        """Write down the boards a table won't reach, now that one of its hands is dead.

        Only the boards of the round it was in the middle of: later rounds get theirs
        when we deal them.  Without this, the pair who were left sitting there would get
        an adjusted score for the boards they were denied in later rounds but nothing at
        all for the rest of this one.

        Does nothing unless somebody at the table has withdrawn -- `_create_hand_with`
        would otherwise seat people at these boards, which is right when a hand was
        abandoned for some other reason.
        """
        import app.models

        withdrawn = app.models.TournamentWithdrawal.objects.pks_withdrawn_from(self)
        if not any(getattr(hand, d).pk in withdrawn for d in app.models.common.attribute_names):
            return

        assert hand.table_display_number is not None
        zb_round_number = app.utils.movements._zb_round_number(hand.board.group)

        with transaction.atomic():
            for _ in range(self.get_movement().boards_per_round_per_table):
                if (
                    app.models.Hand.objects.create_next_hand_at_table(
                        self,
                        zb_table_number=hand.table_display_number - 1,
                        zb_round_number=zb_round_number,
                    )
                    is None
                ):
                    return

    def maybe_advance_round(self) -> bool:
        """If the latest round is over, start the next one (or finish the tournament).

        Returns whether the round was over, so that a caller who has just settled one
        hand can tell whether the table it was at should deal itself another board.

        We keep going while each round we deal is itself already over.  A round is born
        settled when every table in it was due to be played by somebody who has since
        withdrawn, and nothing else would come along to notice: no hand of it will ever
        be played, and nobody will abandon one either.
        """
        advanced = False

        with transaction.atomic():
            while (num_completed_rounds := self.the_round_just_ended()) is not None:
                advanced = True

                # A room or a tournament created with "play N boards" ends once each
                # pair has played N boards, instead of running the movement's extra
                # rounds (which would deal N more boards per table every round).
                cap = self.total_boards_per_pair
                if cap is not None:
                    num_tables = len(self.get_movement().table_settings_by_zb_table_number)
                    if self.hands().filter(is_complete=True).count() >= cap * num_tables:
                        self.maybe_complete()
                        break

                if num_completed_rounds >= self.get_movement().num_rounds:
                    self.maybe_complete()
                    break

                self.create_hands_for_round(zb_round_number=num_completed_rounds)

        return advanced

    def rounds_played(self) -> tuple[int, int]:
        """
        Returns a tuple: the number of *completed* rounds, and the number of :model:`app.hand` s played in the current round.

        Only completed hands count, so this understates progress in a tournament where
        somebody abandoned a hand: those hands are never coming back, but this arithmetic
        goes on waiting for them.  `the_round_just_ended` is the one that decides whether
        play moves on, and it does not use this.  Today nothing outside the tests calls
        this; don't reach for it to answer "is the round over".
        """
        num_completed_hands = self.hands().filter(is_complete=True).count()
        mvmt = self.get_movement()
        num_tables = len(mvmt.table_settings_by_zb_table_number)
        boards_per_round_per_tournament = num_tables * mvmt.boards_per_round_per_table
        rv = divmod(num_completed_hands, boards_per_round_per_tournament)
        logger.debug(f"{num_completed_hands=} {boards_per_round_per_tournament=} => {rv=}")
        return rv

    def pairs_from_existing_hands(self) -> Generator[app.utils.movements.Pair]:
        """I examine my hands, and for each, I *assume* that N and S are partners, as are E and W.  This avoids chaos if a partnership has dissolved since the tournament's signup deadline expired."""
        pairs: set[tuple[Player, Player]] = set()
        for h in (
            self.hands()
            .select_related(*app.models.common.attribute_names)
            .select_related(*[f"{d}__user" for d in app.models.common.attribute_names])
        ):
            p1 = tuple(sorted([h.North, h.South], key=operator.attrgetter("pk")))
            p2 = tuple(sorted([h.East, h.West], key=operator.attrgetter("pk")))
            pairs.add(p1)
            pairs.add(p2)
        for p in pairs:
            yield app.utils.movements.Pair(
                id_=(p[0].pk, p[1].pk), names=f"{p[0].name}, {p[1].name}"
            )

    def create_hands_for_round(self, *, zb_round_number: int) -> list[Hand]:
        rv: list[Hand] = []
        for zb_table_number in range(self.get_movement().num_rounds):
            new_hand = app.models.Hand.objects.create_next_hand_at_table(
                self, zb_table_number=zb_table_number, zb_round_number=zb_round_number
            )
            assert new_hand is not None
            rv.append(new_hand)

            # We deal one board per table here and let each table deal itself the next
            # as it finishes one.  A table with nobody at it never finishes anything, so
            # the rest of its round would go unrecorded -- and then the pairs who were
            # down to meet it on those boards would get no adjusted score for them,
            # while getting one for the round's first board.  Write them all down now.
            if new_hand.is_abandoned:
                self.record_boards_this_table_will_not_play(hand=new_hand)

        return rv

    def _cache_key(self) -> str:
        return f"tournament:{self.pk}"

    def _cache_set(self, value: app.utils.movements.Movement) -> None:
        assert_type(value, app.utils.movements.Movement)
        cache.set(self._cache_key(), value)

    def _cache_get(self) -> app.utils.movements.Movement | None:
        rv = cache.get(self._cache_key())
        assert_type(rv, app.utils.movements.Movement | None)
        return rv

    def get_movement(self) -> app.utils.movements.Movement:
        if (_movement := self._cache_get()) is None:
            if self.hands().exists():
                pairs = list(self.pairs_from_existing_hands())
            else:
                assert self.signup_deadline_has_passed(), (
                    f"t#{self.display_number}: Cannot create a movement until the signup deadline ({self.signup_deadline}) has passed"
                )
                pairs = list(self.signed_up_pairs())
                logger.debug(f"signed_up_pairs => {pairs=}")

            if not pairs:
                msg = f"Tournament #{self.display_number}: Can't create a movement with no pairs!"
                raise NoPairs(msg)

            _movement = app.utils.movements.Movement.from_pairs(
                boards_per_round_per_table=self.boards_per_round_per_table,
                pairs=pairs,
                tournament=self,
            )
            assert _movement.num_phantoms == 0
            self._cache_set(_movement)

        return _movement

    @property
    def play_completion_deadline_display(self):
        """The deadline, unless it is the far-future sentinel (year 9999).

        Rendering that sentinel through a timezone conversion overflows, and a
        deadline in the year 9999 is not information anyway.
        """
        deadline = self.play_completion_deadline
        if deadline is None or deadline.year > 2100:
            return None
        return deadline

    @property
    def completed_at_display(self):
        completed = self.completed_at
        if completed is None or completed.year > 2100:
            return None
        return completed

    def signup_deadline_has_passed(self) -> bool:
        if self.signup_deadline is None:
            return False
        return timezone.now() > self.signup_deadline

    def play_completion_deadline_has_passed(self) -> bool:
        if self.is_paused:
            # A paused tournament does not run out of time; `resume()` moves the
            # deadline by however long the pause lasted.
            return False
        if self.play_completion_deadline is None:
            return False
        return timezone.now() > self.play_completion_deadline

    def is_running(self) -> bool:
        return self.status() is Running

    def status(self) -> type[TournamentStatus]:
        if self.is_complete:
            return Complete

        now = timezone.now()
        if now < self.signup_deadline:
            return OpenForSignup
        if now < self.play_completion_deadline:
            return Running

        logger.warning("I confess I don't understand how we got here.")
        return Complete

    def status_str(self) -> str:
        return self.status().__name__

    @property
    def status_display(self) -> str:
        return app.zh.tournament_status(self.status_str())

    def short_string(self) -> str:
        if self.name:
            return self.name
        return f"第{self.display_number}场"

    def sign_up_player_and_partner(self, player: Player) -> None:
        if self.status() is not OpenForSignup:
            msg = (
                f"第{self.display_number}场现在不能报名了（{self.status_display}），"
                f"报名截止时间是 {self.signup_deadline}"
            )
            raise NotOpenForSignupError(msg)

        for p in (player, player.partner):
            if p is not None and (hand := p.current_hand) is not None and hand.is_stale:
                # Nobody closes a browser tab for us: a half-played hand that stopped
                # half an hour ago still holds its four seats, and `currently_seated`
                # would otherwise block this signup that has nothing to do with it.
                logger.info("%s: 清掉很长时间没人动的 %s，好让 %s 能报名", self, hand, p)
                p.abandon_my_hand(reason="长时间无人出牌，报名时自动离桌", advance_round=True)
                p.refresh_from_db()

        if player.partner is None:
            raise PlayerNeedsPartnerError(f"{player.name} 还没有搭档")
        for p in (player, player.partner):
            if p.is_director:
                raise DirectorCannotPlayError(
                    f"{p.name} 是裁判，不能报名比赛；想让 TA 参赛，"
                    "先在管理台把 TA 变回普通用户。"
                )
        if any(p.currently_seated for p in (player, player.partner)):
            busy = player if player.currently_seated else player.partner
            raise PlayerNotSeatedError(
                f"{busy.name} 还在第{busy.current_hand.board.tournament.display_number}场里"
                f"，先去那一局点「离开牌桌」再报名"
            )

        for p in (player, player.partner):
            su, created = app.models.TournamentSignup.objects.get_or_create(
                defaults=dict(tournament=self), player=p
            )
            # A player has at most one signup (TournamentSignup.player is
            # OneToOne). If they had a leftover one -- e.g. for a tournament that
            # has since finished (completed tournaments finished via the deadline
            # path keep their signup rows) -- re-point it here rather than leaving
            # them stuck enrolled nowhere useful.
            if not created and su.tournament_id != self.pk:
                su.tournament = self
                su.save()

    def signed_up_pairs(self) -> Generator[app.utils.movements.Pair]:
        seen: set[PK] = set()

        for p in (
            self.signed_up_players()
            .select_related("user")
            .select_related("partner")
            .select_related("partner__user")
        ):
            if p.pk not in seen and p.partner.pk not in seen:
                names = f"{p.name}, {p.partner.name}"
                yield app.utils.movements.Pair(id_=[p.pk, p.partner.pk], names=names)
                seen.add(p.pk)
                seen.add(p.partner.pk)

    def signed_up_players(self) -> models.QuerySet:
        from app.models import Player

        return Player.objects.filter(
            player__in=app.models.TournamentSignup.objects.filter(tournament=self).values_list(
                "player", flat=True
            )
        )

    def signed_up_pair_players(self) -> list[tuple[Player, Player]] | None:
        """The two pairs of a four-human event, or None when this isn't one.

        "Four humans" is one table with no computer pairs -- the one case where the
        players may pick their seats before the first card is dealt.  Pairs come back
        in the movement's order (ascending player pk), so the first one is the
        North/South pair until somebody picks otherwise.
        """
        players = list(self.signed_up_players().select_related("partner"))
        if len(players) != 4 or any(p.synthetic for p in players):
            return None

        seen: set[PK] = set()
        pairs: list[tuple[Player, Player]] = []
        for p in players:
            if p.pk in seen:
                continue
            if p.partner is None:
                return None
            seen.update({p.pk, p.partner.pk})
            pairs.append((p, p.partner) if p.pk < p.partner.pk else (p.partner, p))

        if len(seen) != 4:
            return None
        return sorted(pairs, key=lambda pair: (pair[0].pk, pair[1].pk))

    def four_player_seat_map(self) -> dict[str, Player] | None:
        """seat letter -> player, for a four-human event; None when the movement seats them.

        Picks live in RoomSeat rows, the model private rooms already use for the same
        job.  With no rows the seating is the movement's own, so a tournament nobody
        has picked seats in behaves exactly as before.
        """
        pairs = self.signed_up_pair_players()
        if pairs is None:
            return None

        (north, south), (east, west) = pairs
        default = {"N": north, "S": south, "E": east, "W": west}

        picked = {
            row.seat: row.player
            for row in self.room_seats.select_related("player")
            if row.player is not None
        }
        if set(picked) == set(ROOM_SEATS) and {p.pk for p in picked.values()} == {
            p.pk for p in default.values()
        }:
            return picked
        return default

    def __repr__(self) -> str:
        return f"<Tournament #{self.display_number} pk={self.pk}>"

    def __str__(self) -> str:
        rv = f"{self.short_string()}（{self.status_display}）"
        if self.status() is not Complete:
            num_completed = self.hands().filter(is_complete=True).count()
            rv += f"；已打 {num_completed} 副"

        return rv

    def hands(self) -> models.QuerySet:
        from app.models import Hand

        board_set = getattr(self, "board_set", None)
        if board_set is None:
            return Hand.objects.none()
        return Hand.objects.filter(board__in=self.board_set.all()).distinct()

    def abandon_all_hands(self, reason: str) -> None:
        with transaction.atomic():
            player: app.models.Player

            for player in self.players():
                # We are tearing the tournament down, so there is no next round to
                # start; advancing here would deal boards nobody will ever play.
                player.abandon_my_hand(reason=reason, advance_round=False)
                player.save()

    def final_standings(self) -> list[dict]:
        """Every pair's raw score on every board, the total, and their percentage.

        The total is what the user asked for: the plain sum of the raw scores on the
        boards the pair played.  Matchpoints live alongside it, but in a one-table
        room they are all 50% and only the raw total says who won.
        """
        rows: dict[tuple[Player, Player], dict] = {}
        for hand in (
            self.hands()
            .filter(is_complete=True)
            .select_related("board")
            .order_by("board__display_number")
        ):
            final = hand.final_score()
            if final is None:
                continue
            if isinstance(final, int):
                ns_points = ew_points = 0
            else:
                ns_points = final.north_south_points
                ew_points = final.east_west_points

            for pair, points in (
                ((hand.North, hand.South), ns_points),
                ((hand.East, hand.West), ew_points),
            ):
                row = rows.setdefault(
                    pair, {"pair": pair, "total": 0, "boards": {}, "percentage": None}
                )
                row["total"] += points
                row["boards"][hand.board.display_number] = points

        percentages = self.matchpoints_by_pair()
        for pair, row in rows.items():
            if pair in percentages:
                row["percentage"] = percentages[pair][1]

        ordered = sorted(
            rows.values(),
            key=lambda row: (-row["total"], -len(row["boards"])),
        )
        return ordered

    def final_scoreboard(self) -> dict:
        """`final_standings` shaped for a template: header boards plus rows of cells."""
        rows = self.final_standings()
        boards = sorted({b for row in rows for b in row["boards"]})
        return {
            "boards": boards,
            "rows": [
                {
                    "p1": row["pair"][0],
                    "p2": row["pair"][1],
                    "cells": [row["boards"].get(b) for b in boards],
                    "total": row["total"],
                    "percentage": row["percentage"],
                }
                for row in rows
            ],
        }

    def maybe_complete(self) -> None:
        with transaction.atomic():
            if self.hands().count() == 0 and self.play_completion_deadline_has_passed():
                logger.info(
                    "%s: Huh, the play completion deadline passed without any hands being played! I'm deleting myself.",
                    self,
                )
                self.delete()
                return

            if self.is_complete:
                logger.info("Pff, no need to complete '%s' since it's already complete.", self)
                return

            # Every hand is settled -- see `the_round_just_ended` -- when none is still
            # awaiting a call or a play.  An abandoned hand counts, so that a pair
            # walking out doesn't leave the tournament unfinishable.
            all_hands_are_settled = (
                self.hands().exists()
                and not self.hands()
                .filter(is_complete=False, abandoned_because__isnull=True)
                .exists()
            )

            logger.debug(
                "%s", f"{all_hands_are_settled=}; {self.play_completion_deadline_has_passed()=}"
            )
            if all_hands_are_settled or self.play_completion_deadline_has_passed():
                self.completed_at = (
                    timezone.now() if all_hands_are_settled else self.play_completion_deadline
                )
                if self.play_completion_deadline_has_passed():
                    self.abandon_all_hands(
                        reason=f"play completion deadline ({self.play_completion_deadline}) has passed"
                    )
                else:
                    self.players().update(current_hand=None, random_state=None)
                self.save()

    def save(self, *args, **kwargs) -> None:
        if self.is_complete:
            if (victims := app.models.TournamentSignup.objects.filter(tournament=self)).exists():
                logger.debug(
                    "Deleting %s because tournament #%s is complete", victims, self.display_number
                )
                victims.delete()

        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.CheckConstraint(  # type: ignore[call-arg]
                name="%(app_label)s_%(class)s_play_deadline_must_follow_signup_deadline",
                condition=(
                    models.Q(play_completion_deadline__isnull=True)
                    | models.Q(play_completion_deadline__gt=models.F("signup_deadline"))
                ),
            ),
            models.UniqueConstraint(  # type: ignore[call-arg]
                name="%(app_label)s_%(class)s_display_number_unique",
                fields=["display_number"],
            ),
        ]


@admin.register(Tournament)
class TournamentAdmin(admin.ModelAdmin):
    list_display = [
        "display_number",
        "is_complete",
        "tempo_seconds",
        "auto_play_after_seconds",
        "signup_deadline_tz",
        "play_completion_deadline_tz",
    ]

    date_format = "%FT%T%z"

    @admin.display(description="signup deadline")
    def signup_deadline_tz(self, obj):
        return obj.signup_deadline.strftime(self.date_format) if obj.signup_deadline else None

    @admin.display(description="play completion deadline")
    def play_completion_deadline_tz(self, obj):
        return (
            obj.play_completion_deadline.strftime(self.date_format)
            if obj.play_completion_deadline
            else None
        )


ROOM_SEATS = ("N", "E", "S", "W")
ROOM_SEAT_LABELS = {"N": "北", "E": "东", "S": "南", "W": "西"}
ROOM_PARTNER_SEAT = {"N": "S", "S": "N", "E": "W", "W": "E"}


class RoomSeat(models.Model):
    """Who sits where in a private room, before the first card is dealt.

    A private room is four seats at one table: North and South are partners, East
    and West are partners.  People join one seat at a time -- no bot partner is
    invented for them -- and may move to any free seat until the room starts.
    """

    SEATS = ROOM_SEATS
    SEAT_LABELS = ROOM_SEAT_LABELS
    PARTNER_SEAT = ROOM_PARTNER_SEAT

    tournament = models.ForeignKey(
        "Tournament", on_delete=models.CASCADE, related_name="room_seats"
    )
    seat = models.CharField(
        max_length=1, choices=[(seat, ROOM_SEAT_LABELS[seat]) for seat in ROOM_SEATS]
    )
    player = models.ForeignKey(
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="room_seats",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "seat"],
                name="%(app_label)s_%(class)s_one_player_per_seat",
            ),
        ]
        ordering = ["seat"]

    def __str__(self) -> str:
        occupant = self.player.name if self.player is not None else "空"
        return f"{self.SEAT_LABELS[self.seat]} {occupant}"
