from __future__ import annotations

import dataclasses
import datetime
import logging
import time
from collections.abc import Generator, Iterable
from typing import TYPE_CHECKING, Any

import more_itertools
from django.contrib import admin
from django.core.cache import cache
from django.db import Error, models, transaction
from django.db.models import Q
from django.db.models.query import QuerySet
from django.http import Http404
from django.utils import timezone
from django.utils.functional import cached_property
from django_eventstream import send_event  # type: ignore [import-untyped]
from django_extensions.db.models import TimeStampedModel  # type: ignore [import-untyped]
from django_prometheus.models import ExportModelOperationsMixin  # type: ignore [import-untyped]

import app.zh
from app.rules import CBS, Auction, AuctionException, BrokenDownScore, HandTranscript, Seat
from app.rules import Bid as libBid
from app.rules import Call as libCall
from app.rules import Card as libCard
from app.rules import Hand as libHand
from app.rules import Player as libPlayer
from app.rules import PlayError as libPlayError
from app.rules import Table as libTable
from app.sse_channels import SSEChannels
from app.sse_events import SSEEventTypes, create_player_hand_event, create_table_event

from ..utils import movements
from .common import PRACTICE_BOARD_GROUP, attribute_names
from .player import Player
from .tournament import Tournament
from .types import PK, PK_from_str
from .utils import assert_type

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from django.db.models.manager import RelatedManager

logger = logging.getLogger(__name__)


class AuctionError(Exception):
    pass


class HandError(Exception):
    pass


class PlayError(Exception):
    pass


# How long a hand has to sit untouched before we decide the table is empty.  Every
# call and every play stamps `Hand.last_action_time`, so this only fires on hands where
# nobody is doing anything -- not on somebody who is merely slow to think.
STALE_HAND_AFTER = datetime.timedelta(minutes=30)


class TournamentIsOver(HandError):
    pass


class RoundIsOver(HandError):
    pass


@dataclasses.dataclass
class TrickTuple:
    seat: Seat
    card: libCard
    winner: bool


TrickTuples = list[TrickTuple]


def summarize(thing):
    if isinstance(thing, str):
        ellipses = ""
        if len(thing) > 20:
            ellipses = "..."
        return thing[0:20] + ellipses
    elif isinstance(thing, dict):
        return {k: summarize(v) for k, v in thing.items()}
    elif isinstance(thing, list):
        return [summarize(elt) for elt in thing]
    else:
        return thing


def send_timestamped_event(
    *, channel: str, event_type: str, data: dict[str, Any], when: float | None = None
) -> None:
    if when is None:
        when = time.time()

    logger.debug(f"Sending {summarize(data)=} as {event_type=} to {channel=}")
    send_event(channel=channel, event_type=event_type, data=data | {"time": when})


def enrich(qs: QuerySet) -> QuerySet:
    amended_attr_names = [f"{a}__user" for a in attribute_names]
    return qs.select_related("board", "board__tournament", *attribute_names, *amended_attr_names)


class HandManager(models.Manager):
    from . import Board

    def _update_redundant_fields(self):
        for instance in self.all():
            instance._update_redundant_fields()

    def prepop(self) -> QuerySet:
        return enrich(self)

    # Like django.shortcuts.get_object_or_404(app.models.Hand, pk=pk), but does a buncha "select_related" for efficiency.
    def get_or_404(self, pk: PK) -> Hand:
        try:
            return self.prepop().get(pk=pk)
        except Hand.DoesNotExist:
            raise Http404("No Hand matches the given query.")

    def _create_hand_with(
        self,
        *,
        pnb: movements.PlayersAndBoardsForOneRound,
        board: Board,
        seat_map: dict[str, Player] | None,
    ) -> Hand | None:
        q = pnb.quartet
        ns = q.ns
        ew = q.ew
        n_k, s_k = ns.id_
        e_k, w_k = ew.id_

        # A four-human event may have picked its own seats (see
        # Tournament.four_player_seat_map); honor that when the quartet is exactly
        # those four.  Anything else -- more pairs, or an event nobody picked seats
        # in -- is seated by the movement, as always.
        by_pk = {pk: Player.objects.get(pk=pk) for pk in (n_k, e_k, s_k, w_k)}
        if seat_map is not None and {p.pk for p in seat_map.values()} == set(by_pk):
            North, East, South, West = (
                seat_map["N"],
                seat_map["E"],
                seat_map["S"],
                seat_map["W"],
            )
        else:
            North, East, South, West = by_pk[n_k], by_pk[e_k], by_pk[s_k], by_pk[w_k]

        seating = dict(
            board=board,
            North=North,
            East=East,
            South=South,
            West=West,
            table_display_number=pnb.table_number,
        )

        import app.models

        withdrawn = app.models.TournamentWithdrawal.objects.pks_withdrawn_from(board.tournament)
        if absentees := [p for p in (North, East, South, West) if p.pk in withdrawn]:
            return self.create_unplayable(
                reason=f"{', '.join(sorted(p.name for p in absentees))} left the tournament",
                **seating,
            )

        return self.create(**seating)

    def create_next_hand_at_table(
        self,
        tournament: Tournament,
        zb_table_number: int,
        zb_round_number: int,
        *,
        seat_map: dict[str, Player] | None = None,
    ) -> Hand | None:
        if seat_map is None:
            seat_map = tournament.four_player_seat_map()
        with transaction.atomic():
            hands_already_played_at_this_table = self.filter(
                board__group=movements._group_letter(zb_round_number),
                board__tournament=tournament,
                table_display_number=zb_table_number + 1,
            )

            boards_already_played_at_this_table = set(
                [h.board for h in hands_already_played_at_this_table]
            )

            mvmt = tournament.get_movement()

            pnb = mvmt.players_and_boards_for(
                zb_round_number=zb_round_number, zb_table_number=zb_table_number
            )
            for candidate_board in pnb.board_group.boards:
                if candidate_board not in boards_already_played_at_this_table:
                    return self._create_hand_with(
                        pnb=pnb, board=candidate_board, seat_map=seat_map
                    )

            return None

    def create_unplayable(self, *, reason: str, **kwargs) -> Hand:
        """Write down a hand that nobody is going to play, and seat nobody at it.

        The movement is fixed when play starts, so it goes on scheduling a pair for
        later rounds after they have walked out.  Rather than deal them back in, we
        record the hand abandoned from birth.  That tells the tournament this table is
        done with the round, and it leaves something for an adjusted score to attach to
        when we get to Law 12 (TODO.txt, the Splitsville item).

        Nobody is seated: the pair who left are gone, and the opponents they were due to
        meet should stay free for the next round.
        """
        rv: Hand = super().create(abandoned_because=reason[:200], **kwargs)
        rv.last_action_time = rv.created
        rv.save()

        logger.info("Nobody will play %s: %s", rv, reason)
        return rv

    def create(self, *args, **kwargs) -> Hand:
        board = kwargs.get("board")
        assert board is not None

        players = [kwargs[direction] for direction in attribute_names]

        p: Player
        for p in players:
            if p.current_hand is not None and not p.current_hand.is_complete:
                msg = f"Cannot seat {p.name} because they are currently playing {p.current_hand}"
                raise HandError(msg)

            if (h := p.hand_at_which_we_played_board(board)) is not None:
                msg = (
                    f"Whoa buddy: {p.name} has already played board #{board.display_number} at {h}"
                )
                raise HandError(msg)

        rv = super().create(*args, **kwargs)
        rv.last_action_time = rv.created
        rv.save()

        # This is the only place anything seats a player.  Two places unseat one:
        # Player.abandon_my_hand, and Tournament.maybe_complete when the last hand of the
        # tournament is played.
        for direction in attribute_names:
            p = kwargs[direction]
            p.current_hand = rv
            p.save()

        logger.debug(
            "New hand: %s, played by %s",
            rv,
            [p.name for p in players],
        )

        return rv


class Hand(ExportModelOperationsMixin("hand"), TimeStampedModel):  # type: ignore[misc]
    """All the calls and plays for a given hand."""

    if TYPE_CHECKING:
        call_set = RelatedManager["Call"]()
        play_set = RelatedManager["Play"]()
    direction_names = attribute_names
    objects = HandManager()

    from . import Board

    board = models.ForeignKey[Board]("Board", on_delete=models.CASCADE)

    # This field is redundant, in that we could compute it on-demand from the transcript.  But I suspect that is slow.
    is_complete = models.BooleanField(default=False)

    # CASCADE points *from* the account to its hands: deleting a Player deletes the
    # hands they played.  It must never be the other way round -- see
    # Player.current_hand, which is SET_NULL so that deleting a hand (a tournament
    # teardown, a purge, the admin site) leaves the person and their account alone.
    North = models.ForeignKey["Player"](
        "Player",
        on_delete=models.CASCADE,
        related_name="north",
    )
    East = models.ForeignKey["Player"](
        "Player",
        on_delete=models.CASCADE,
        related_name="east",
    )
    South = models.ForeignKey["Player"](
        "Player",
        on_delete=models.CASCADE,
        related_name="south",
    )
    West = models.ForeignKey["Player"](
        "Player",
        on_delete=models.CASCADE,
        related_name="west",
    )

    table_display_number = models.SmallIntegerField()

    open_access = models.BooleanField(
        default=False,
        db_comment='For debugging only! Settable via the admin site, and maaaaybe by a special "god-mode" switch in the UI',
    )  # type: ignore

    abandoned_because = models.CharField(max_length=200, null=True)

    last_action_time = models.DateTimeField(default=timezone.now)

    # ── 声称（claim）───────────────────────────────────────────────────────────
    # 庄家说“剩下的我全拿 N 墩”，防守方点确认后这一副就直接结算，不再一张张出。
    claim_by = models.ForeignKey["Player"](
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="claims_made",
        db_comment="The declarer who offered the claim; NULL when none is pending",
    )
    claimed_tricks = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        db_comment="Tricks the declarer claims to take, out of 13",
    )
    claim_accepted_by = models.ForeignKey["Player"](
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="claims_accepted",
        db_comment="A defender who accepted the claim",
    )
    claim_accepted_at = models.DateTimeField(null=True, blank=True)

    @property
    def has_pending_claim(self) -> bool:
        return self.claim_by_id is not None and self.claim_accepted_at is None

    @property
    def is_claimed(self) -> bool:
        return self.claim_accepted_at is not None

    def claim(self, *, player: Player, tricks: int) -> None:
        """Declarer offers to take `tricks`. Defenders still have to accept."""
        if self.declarer is None:
            raise HandError("还没叫出定约，不能声称。")
        if player != self.model_declarer:
            raise HandError("只有庄家可以声称。")
        if self.is_complete or self.is_abandoned:
            raise HandError("这一副已经结束了。")
        if not 0 <= tricks <= 13:
            raise HandError("墩数得在 0 到 13 之间。")

        self.claim_by = player
        self.claimed_tricks = tricks
        self.claim_accepted_by = None
        self.claim_accepted_at = None
        self.save(
            update_fields=[
                "claim_by",
                "claimed_tricks",
                "claim_accepted_by",
                "claim_accepted_at",
            ]
        )

    def _defender_pks(self) -> set[int]:
        """The two defenders: everybody seated except the declarer and the dummy.

        Empty until the auction settles, because there is no declarer before then.
        """
        declarer = self.model_declarer
        if declarer is None:
            return set()

        excluded = {declarer.pk}
        dummy = self.model_dummy
        if dummy is not None:
            excluded.add(dummy.pk)
        return {p.pk for p in self.players()} - excluded

    def accept_claim(self, *, player: Player) -> None:
        """A defender agrees. The hand is over, with the claimed number of tricks."""
        if not self.has_pending_claim:
            raise HandError("现在没有待确认的声称。")
        if player.pk not in self._defender_pks():
            raise HandError("只有防守方可以确认声称。")

        self.claim_accepted_by = player
        self.claim_accepted_at = timezone.now()
        self.is_complete = True
        self.save(update_fields=["claim_accepted_by", "claim_accepted_at", "is_complete"])

        # A claimed hand is a finished hand: settle it (clear bot flags, deal the next
        # board, or finish the tournament) the same way a played-out one is settled.
        self.do_end_of_hand_stuff()

    def reject_claim(self, *, player: Player) -> None:
        if not self.has_pending_claim:
            raise HandError("现在没有待确认的声称。")
        if player.pk not in self._defender_pks():
            raise HandError("只有防守方可以拒绝声称。")
        self.claim_by = None
        self.claimed_tricks = None
        self.save(update_fields=["claim_by", "claimed_tricks"])

    def claimed_score(self) -> BrokenDownScore | None:
        """What the hand is worth once a claim is accepted, or None if it isn't."""
        if not self.is_claimed or self.claimed_tricks is None:
            return None

        contract = self.get_xscript().auction.status
        declarer = getattr(contract, "declarer", None)
        if declarer is None:
            return None

        declarer_is_ns = declarer.seat.value in ("N", "S")
        decl_tricks = self.claimed_tricks
        ns_tricks, ew_tricks = (decl_tricks, 13 - decl_tricks) if declarer_is_ns else (
            13 - decl_tricks,
            decl_tricks,
        )

        score = BrokenDownScore(
            declarer_vuln=(
                self.board.ns_vulnerable if declarer_is_ns else self.board.ew_vulnerable
            ),
            declarer_tricks=decl_tricks,
            contract=contract,
        )
        score.north_south_tricks = ns_tricks
        score.east_west_tricks = ew_tricks
        if declarer_is_ns:
            if score.total < 0:
                score.east_west_points, score.north_south_points = -score.total, 0
            else:
                score.east_west_points, score.north_south_points = 0, score.total
        else:
            if score.total < 0:
                score.east_west_points, score.north_south_points = 0, -score.total
            else:
                score.east_west_points, score.north_south_points = score.total, 0
        return score

    def final_score(self) -> BrokenDownScore | None | int:
        """The score to use for this hand: a claimed result if there is one."""
        claimed = self.claimed_score()
        if claimed is not None:
            return claimed
        return self.get_xscript().final_score()

    def _clear_bot_flags(self) -> None:
        p: Player
        for p in (getattr(self, direction) for direction in attribute_names):
            if not p.synthetic:
                p.allow_bot_to_play_for_me = False
                p.save(update_fields=["allow_bot_to_play_for_me"])

    def _update_redundant_fields(self):
        x = self.get_xscript()
        self.is_complete = (x.auction.status is Auction.PassedOut) or x.num_plays == 52
        self.save(update_fields=["is_complete"])

    @cached_property
    def tournament(self) -> Tournament:
        return self.board.tournament

    def last_action(self) -> tuple[datetime.datetime, str]:
        rv = (self.created, "joined hand")
        if (
            most_recent_call_time := self.calls.aggregate(models.Min("created"))["created__min"]
        ) is not None:
            if most_recent_call_time > rv[0]:  # it better be, but you never know
                rv = (most_recent_call_time, "called")
        if (
            most_recent_play_time := self.plays.aggregate(models.Min("created"))["created__min"]
        ) is not None:
            if most_recent_play_time > rv[0]:
                rv = (most_recent_play_time, "played")
        return rv

    def _check_for_expired_tournament(self) -> None:
        tour = self.tournament
        if tour.play_completion_deadline_has_passed():
            deadline = tour.play_completion_deadline
            assert deadline is not None

            tour.completed_at = deadline
            tour.save()

            msg = f"Tournament #{tour.display_number}'s play completion deadline ({deadline.isoformat()}) has passed!"
            raise HandError(msg)

    @property
    def event_table_html_channel(self):
        return SSEChannels.table_html(self.pk)

    @staticmethod
    def hand_pk_from_event_table_html_channel(cn: str) -> PK | None:
        pieces = cn.split("table:html:")
        if len(pieces) != 2:
            return None
        return PK_from_str(pieces[1])

    @property
    @admin.display
    def is_abandoned(self) -> bool:
        return self.abandoned_because is not None

    @property
    @admin.display
    def is_stale(self) -> bool:
        """Has this hand stopped happening?

        Nothing in the game closes a browser tab.  Somebody who walks away mid-hand
        leaves `Player.current_hand` pointing here forever, and `currently_seated`
        (which is exactly "current_hand is not None") then refuses to sign them up for
        anything, including tournaments they are demonstrably not playing.  A hand
        nobody has touched for half an hour is the closest thing to proof that the
        table is empty, so treat it as abandoned and let the seat go.
        """
        if self.is_complete or self.is_abandoned:
            return False

        return (timezone.now() - self.last_action_time) > STALE_HAND_AFTER

    def send_HTML_to_player(self, *, player: Player, data: dict[str, Any]) -> None:
        send_timestamped_event(
            channel=player.event_HTML_hand_channel,
            event_type=SSEEventTypes.PLAYER_HAND,
            data=data,
        )

    def send_JSON_to_players(self, *, event_type: str, data: dict[str, Any]) -> None:
        for p in self.players():
            send_timestamped_event(
                channel=p.event_JSON_hand_channel, event_type=event_type, data=data
            )

    # These attributes are set by view code.  The values come from method calls that take a Player as an argument; we do
    # this because it's not possible for the template to invoke a method that requires an argument.
    summary_for_this_viewer: str
    score_for_this_viewer: str | int

    @cached_property
    def libPlayers_by_libSeat(self) -> dict[Seat, libPlayer]:
        assert self.North is not None
        assert self.East is not None
        assert self.South is not None
        assert self.West is not None

        return {
            Seat.NORTH: libPlayer(
                seat=Seat.NORTH,
                name=self.North.name,
            ),
            Seat.EAST: libPlayer(
                seat=Seat.EAST,
                name=self.East.name,
            ),
            Seat.SOUTH: libPlayer(
                seat=Seat.SOUTH,
                name=self.South.name,
            ),
            Seat.WEST: libPlayer(
                seat=Seat.WEST,
                name=self.West.name,
            ),
        }

    @cached_property
    def lib_table_with_cards_as_dealt(self) -> libTable:
        players = list(self.libPlayers_by_libSeat.values())
        for p in players:
            assert_type(p, libPlayer)
        return libTable(players=players)

    def _cache_key(self) -> str:
        return f"hand:{self.pk}"

    def _cache_set(self, value: HandTranscript) -> None:
        assert_type(value, HandTranscript)
        cache.set(self._cache_key(), value)

    def _cache_get(self) -> HandTranscript | None:
        rv = cache.get(self._cache_key())
        assert_type(rv, HandTranscript | None)
        return rv

    def _discard_cached_xscript_if_stale(self) -> None:
        """Two writers can race to update the cached transcript, and the loser's call or play then goes missing from
        it.  The rows are the truth, so a cached transcript that disagrees with them gets thrown away, and the next
        get_xscript rebuilds it.  Only writers call this, because it costs two queries."""
        x = self._cache_get()
        if x is None:
            return
        if (
            x.num_plays != self.play_set.count()
            or len(x.auction.player_calls) != self.call_set.count()
        ):
            logger.warning("%s: cached transcript disagrees with the database; rebuilding it", self)
            cache.delete(self._cache_key())

    def get_xscript(self) -> HandTranscript:
        # Kibitz delay: a spectator watching a hand in progress must not see the last
        # few seconds. `views.hand` stamps this on the instance before rendering (see
        # `_apply_kibitz_delay`), which makes every nested `get_xscript()` -- and the
        # PBN exporter -- agree, without threading a parameter through every renderer.
        cutoff = getattr(self, "_xscript_cutoff", None)
        if cutoff is not None:
            return self._build_xscript(cutoff=cutoff)

        if (_xscript := self._cache_get()) is None:
            _xscript = self._build_xscript()
            self._cache_set(_xscript)

        return _xscript

    def _build_xscript(self, cutoff: datetime.datetime | None = None) -> HandTranscript:
        """Replay the records, optionally only those written by `cutoff`."""
        calls = list(self.calls)
        plays = list(self.plays)
        if cutoff is not None:
            calls = [call for call in calls if call.created <= cutoff]
            plays = [play for play in plays if play.created <= cutoff]

        lib_table = self.lib_table_with_cards_as_dealt
        auction = Auction(table=lib_table, dealer=Seat(self.board.dealer))
        dealt_cards_by_seat: CBS = {
            Seat(direction): self.board.cards_for_direction_letter(direction)
            for direction in "NESW"
        }

        for seat, call in zip(self._seat_cycle_starting_with_dealer, calls):
            player = self.libPlayers_by_libSeat[seat]
            auction.append_located_call(player=player, call=call.libraryThing)

        xscript = HandTranscript(
            table=lib_table,
            auction=auction,
            ns_vuln=self.board.ns_vulnerable,
            ew_vuln=self.board.ew_vulnerable,
            dealt_cards_by_seat=dealt_cards_by_seat,
        )

        for play in plays:
            xscript.add_card(libCard.deserialize(play.serialized))

        return xscript

    def serializable_xscript(self) -> Any:
        return self.get_xscript().serializable()

    def add_call(self, *, call: libCall, player: Player | None = None) -> None:
        """If `player` is given, the call is refused unless it's their turn to call -- so a
        caller that decided earlier can't have a stale call applied for someone else."""
        assert_type(call, libCall)

        if self.is_abandoned:
            msg = f"Hand {self} is abandoned: {self.abandoned_because}"
            raise AuctionError(msg)

        if self.board.tournament.is_paused:
            raise AuctionError("比赛已暂停，等裁判恢复后再叫牌。")

        self._check_for_expired_tournament()
        self._discard_cached_xscript_if_stale()

        whose_turn = self.player_who_may_call
        if whose_turn is None:
            raise AuctionError("现在不该任何人叫牌。")

        if player is not None and player != whose_turn:
            raise AuctionError(f"还没轮到 {player.name} 叫牌，现在该 {whose_turn.name}。")
        player = whose_turn

        try:
            the_call = self.call_set.create(
                serialized=call.serialize(), explanation=call.explanation
            )
        except (Error, AuctionException) as e:
            raise AuctionError(str(e)) from e

        self.last_action_time = the_call.created
        self.save()
        player.last_action = (the_call.created, "called")  # type: ignore [assignment]
        player.save(update_fields=["last_action"])  # FIX: Only update last_action field

        logger.debug(
            "%s: %s (%d) called %s; last_action_time is %s",
            self,
            player,
            player.pk,
            call,
            self.last_action_time,
        )

        if not self.declarer and self.get_xscript().final_score() is not None:
            self.do_end_of_hand_stuff()

    def add_play_from_model_player(self, *, player: Player, card: libCard) -> Play:
        assert_type(player, Player)
        assert_type(card, libCard)

        if self.is_abandoned:
            msg = f"Hand {self} is abandoned: {self.abandoned_because}"
            raise PlayError(msg)

        if self.board.tournament.is_paused:
            raise PlayError("比赛已暂停，等裁判恢复后再出牌。")

        self._check_for_expired_tournament()
        self._discard_cached_xscript_if_stale()

        if self.next_seat_to_play is None:
            msg = "现在不该任何人出牌。"
            raise PlayError(msg)

        whose_turn = self.player_who_controls_seat(self.next_seat_to_play, right_this_second=True)
        if player != whose_turn:
            raise PlayError(f"还没轮到 {player.name} 出牌，现在该 {whose_turn.name}。")

        try:
            rv = self.play_set.create(hand=self, serialized=card.serialize())
        except (Error, libPlayError) as e:
            raise PlayError(app.zh.play_error(str(e))) from e

        self.last_action_time = rv.created
        self.save()
        player.last_action = (rv.created, "played")  # type: ignore [assignment]
        player.save(update_fields=["last_action"])  # FIX: Only update last_action field

        logger.debug(
            "%s: %s (%d) played %s",
            self,
            player,
            player.pk,
            card,
        )

        # The SSE fan-out for this play now lives in
        # app.broadcast.broadcast_after_play, driven by the app_play INSERT
        # trigger. What stays here is the state change a broadcast can't do for
        # us: completing the hand.
        if self.get_xscript().final_score() is not None:
            self.do_end_of_hand_stuff()

        return rv

    def _get_current_bidding_box_html_for_player(self, p: Player) -> str:
        from app.views.hand import _bidding_box_HTML_for_hand_for_player

        return _bidding_box_HTML_for_hand_for_player(self, p)

    def _get_current_trick_html(self) -> str:
        from app.views.hand import _three_by_three_HTML_for_trick

        return _three_by_three_HTML_for_trick(self)

    def _get_current_seat_html(
        self, *, seat: Seat, viewer: Player, viewer_may_control_this_seat: bool
    ) -> str:
        from app.views.hand import _hand_HTML_for_seat

        return _hand_HTML_for_seat(
            hand=self,
            seat=seat,
            viewer=viewer,
            viewer_may_control_this_seat=viewer_may_control_this_seat,
        )

    @staticmethod
    def has_player(player: Player | int | str) -> Q:
        expression = Q(pk__in=[])
        for direction in attribute_names:
            expression |= Q(**{direction: player})

        return expression

    def send_HTML_update_to_appropriate_channels(self, *, last_seat: Seat) -> None:
        current_seat = self.next_seat_to_call or self.next_seat_to_play

        for seat in (last_seat, current_seat):
            if seat is None:
                assert self.is_complete or self.is_abandoned, (
                    f"{self} is neither complete nor abandoned; yet there is no current seat??"
                )
                continue

            controlling_player = self.player_who_controls_seat(seat, right_this_second=False)
            recipients: Iterable[Player]
            # Dummy's cards are public to the table once the opening lead is down.
            # We do not check the lead here: `app.visibility.may_see_cards`, which
            # the rendering does check, holds dummy back until then, so a recipient
            # who is too early simply gets the "13 cards" summary.
            if self.dummy is not None and seat == self.dummy.seat:
                recipients = self.players()
            else:
                recipients = [controlling_player]

            for r in recipients:
                self.send_HTML_to_player(
                    data=create_player_hand_event(
                        current_hand_direction=seat.name,
                        current_hand_html=self._get_current_seat_html(
                            seat=seat,
                            viewer=r,
                            viewer_may_control_this_seat=r == controlling_player,
                        ),
                        tempo_seconds=self.tournament.tempo_seconds,
                                ),
                    player=r,
                )

    def do_end_of_hand_stuff(self) -> None:
        with transaction.atomic():
            assert self.is_complete
            assert self.table_display_number is not None

            self._clear_bot_flags()

            # 练习局打完就完了：没有下一副，也没有轮转。
            if self.board.group == PRACTICE_BOARD_GROUP:
                return

            if not self.tournament.maybe_advance_round():
                board_group = getattr(self.board, "group", "?")
                new_hand = Hand.objects.create_next_hand_at_table(
                    tournament=self.tournament,
                    zb_table_number=self.table_display_number - 1,
                    zb_round_number=movements._zb_round_number(board_group),
                )
                if new_hand is not None:
                    logger.info(f"Just created new hand {new_hand}")
                else:
                    logger.info(
                        f"We've played all the boards in tournament #{self.tournament.display_number}, board group {self.board.group}, at table #{self.table_display_number}"
                    )

    @property
    def auction(self) -> Auction:
        return self.get_xscript().auction

    @property
    def declarer(self) -> libPlayer | None:
        if not self.auction.found_contract:
            return None
        return self.auction.declarer

    @property
    def model_declarer(self) -> Player | None:
        libDeclarer = self.declarer
        if libDeclarer is None:
            return None
        return getattr(self, libDeclarer.seat.name)

    @property
    def dummy(self) -> libPlayer | None:
        if not self.auction.found_contract:
            return None
        return self.auction.dummy

    @property
    def model_dummy(self) -> Player | None:
        libDummy = self.dummy
        if not libDummy:
            return None
        return getattr(self, libDummy.seat.name)

    @property
    def next_seat_to_call(self) -> Seat | None:
        if self.is_abandoned:
            return None

        if self.auction.status is Auction.Incomplete:
            libAllowed = self.auction.allowed_caller()
            assert libAllowed is not None
            return libAllowed.seat

        return None

    # For UI stuff, "player_who_controls_seat" is likely what you want here.
    @property
    def player_who_may_call(self) -> Player | None:
        s = self.next_seat_to_call
        if s is None:
            return None
        return getattr(self, s.name)

    # For UI stuff, "player_who_controls_seat" is likely what you want here.
    @property
    def player_who_may_play(self) -> Player | None:
        if self.is_abandoned:
            return None

        if not self.auction.found_contract:
            return None

        seat_who_may_play = self.get_xscript().next_seat_to_play()
        if seat_who_may_play is None:
            return None

        return getattr(self, seat_who_may_play.name)

    @property
    def active_seat_name(self) -> str:
        if (nsp := self.next_seat_to_play) is not None:
            return nsp.name

        return ""

    def player_who_controls_seat(self, seat: Seat, right_this_second: bool) -> Player:
        for d in self.direction_names:
            p: Player = getattr(self, d)
            assert p.current_hand == self, (
                f"So like {p.name}'s current hand is {p.current_hand=}, but I am {self=}"
            )
            if p.controls_seat(seat=seat, right_this_second=right_this_second):
                return p

        raise Exception(
            f"Internal error: no player controls {seat.name=} of hand {self} ({self.pk=})"
        )

    @property
    def next_seat_to_play(self) -> Seat | None:
        if not self.auction.found_contract:
            return None

        xscript = self.get_xscript()
        return xscript.next_seat_to_play()

    def modPlayer_by_seat(self, seat: Seat) -> Player:
        return getattr(self, seat.name)

    # Do `Hand.objects.select_related(*attribute_names)` when fetching users, lest you do lots of extra queries.
    def players(self) -> Generator[Player]:
        # Player.objects.filter(pk__in=self.player_pks()) is a simpler query, but it ignores any prefetching we may have
        # done.
        for attribute_name in attribute_names:
            yield getattr(self, attribute_name)

    def player_pks(self) -> list[PK]:
        # Slight kludge -- I used to have `getattr(self, direction).pk`, but that fetched each player from the db, then
        # threw away everything but the pk.
        return [getattr(self, f"{direction}_id") for direction in self.direction_names]

    @cached_property
    def players_by_direction_letter(self) -> dict[str, Player]:
        return {
            direction[0].upper(): getattr(self, direction) for direction in self.direction_names
        }

    @cached_property
    def direction_letters_by_player(self) -> dict[Player, str]:
        return {v: k for k, v in self.players_by_direction_letter.items()}

    # ── 裁判改座位 ────────────────────────────────────────────────────────────
    # 座位就是这四个外键，`Player.current_direction()` 反着查这张表，所以换座位只是
    # 改这四个字段——但缓存的牌谱里绑着人，必须一起丢掉。

    def _partnership_sets(self, seats: dict[str, Player]) -> set[frozenset[int]]:
        """南北一对、东西一对，作为 pk 集合。换座位前后必须相等。"""
        return {
            frozenset({seats["North"].pk, seats["South"].pk}),
            frozenset({seats["East"].pk, seats["West"].pk}),
        }

    def seat_name_of(self, player: Player) -> str | None:
        """Which seat (`"North"`…) is `player` at, or None if they are not here?"""
        for name in self.direction_names:
            if getattr(self, name).pk == player.pk:
                return name
        return None

    PARTNER_SEAT_NAME = {
        "North": "South",
        "South": "North",
        "East": "West",
        "West": "East",
    }

    def swap_with_partner(self, player: Player) -> str:
        """和搭档对调座位，返回换过去以后的座位名。

        这一副**开牌之前**才允许：开牌之后再换，庄家、明手的身份跟着座位走，桌上
        四个人都会糊涂。整对换边要对手同意，那是裁判的活（见 `reseat`）。
        """
        seat = self.seat_name_of(player)
        if seat is None:
            raise HandError("你不在这副牌里。")

        if self.get_xscript().num_plays > 0:
            raise HandError("已经开牌了，这一副不能再换座位。")

        partner_seat = self.PARTNER_SEAT_NAME[seat]
        arrangement = {name: getattr(self, name) for name in self.direction_names}
        arrangement[seat], arrangement[partner_seat] = (
            arrangement[partner_seat],
            arrangement[seat],
        )
        self.reseat(arrangement)
        return partner_seat

    def reseat(self, arrangement: dict[str, Player]) -> None:
        """把四个座位按 `arrangement`（座位名 -> 选手）重新摆一遍。

        允许同桌的两对搭档互相换位（北↔南、东↔西），也允许整对换边（南北那对去
        打东西），但**不允许把搭档拆开**：记分是按“这一桌的南北是一对”算的，拆开
        会让这一副的结果记到两个不是搭档的人头上。
        """
        if set(arrangement) != set(self.direction_names):
            raise HandError(f"座位名不对：{sorted(arrangement)}")

        if self.is_complete or self.is_abandoned:
            raise HandError("这一副已经结束了，改座位没有意义。")

        old = {name: getattr(self, name) for name in self.direction_names}
        if sorted(p.pk for p in arrangement.values()) != sorted(p.pk for p in old.values()):
            raise HandError("只能在本来坐在这桌上的四个人之间换座位。")

        if self._partnership_sets(arrangement) != self._partnership_sets(old):
            raise HandError(
                "这样会把一对搭档拆到对家去，记分会乱。要换边请把两位搭档一起换。"
            )

        if arrangement == old:
            return

        for name, player in arrangement.items():
            setattr(self, name, player)
        self.save(update_fields=list(arrangement))

        # 牌谱里记着“哪个人坐在哪一家”，人换了它就过期了。
        cache.delete(self._cache_key())

        # 四个人的页面都得重画：自己手里那 13 张牌换了人，座位牌子也换了。
        send_timestamped_event(
            channel=self.event_table_html_channel,
            event_type=SSEEventTypes.TABLE,
            data=create_table_event(reseated=True),
        )

        logger.info(
            "%s: 裁判改座位 -> %s",
            self,
            {name: arrangement[name].name for name in self.direction_names},
        )

    def set_bot_playing(self, *, seat: str, playing: bool) -> Player:
        """让电脑替 `seat` 上的这位选手打（或还给本人）。

        注意这里**不换人**：座位上的选手还是他，记分、搭档关系都照旧，只是叫牌和
        出牌由 `app.practice.advance_bots` 代劳。有人掉线、或者干脆没人来的时候，
        这样能把这副牌打完，而不是作废掉。
        """
        if seat not in self.direction_names:
            raise HandError(f"没有这个座位：{seat}")

        if self.is_complete or self.is_abandoned:
            raise HandError("这一副已经结束了，不用再让电脑代打了。")

        player: Player = getattr(self, seat)
        if not playing and player.synthetic:
            # 合成玩家的 `allow_bot_to_play_for_me` 是数据库约束，不能关：它没有
            # 真人会来点牌，关掉就等于把这副牌挂死。
            raise HandError(f"{player.name} 本来就是电脑，没有「本人」可以交还。")

        player.allow_bot_to_play_for_me = playing
        player.save(update_fields=["allow_bot_to_play_for_me"])
        logger.info("%s: %s 的电脑代打 -> %s", self, player.name, playing)
        return player

    def toggle_open_access(self) -> None:
        """Debug switch: show every seat's cards on the hand page."""
        self.open_access = not self.open_access
        self.save(update_fields=["open_access"])

    def current_cards_by_seat(self, *, as_dealt: bool = False) -> dict[Seat, set[libCard]]:
        rv = {}
        for direction_letter, cardstring in self.board.hand_strings_by_direction_letter.items():
            seat = Seat(direction_letter)
            rv[seat] = {libCard.deserialize(c) for c in more_itertools.sliced(cardstring, 2)}

        if as_dealt:
            return rv

        if self.auction.found_contract:
            for tt in self.annotated_plays:
                rv[tt.seat].remove(tt.card)

        return rv

    def players_remaining_cards(self, *, player: libPlayer) -> libHand:
        ccbs = self.current_cards_by_seat()
        return libHand(cards=list(ccbs[player.seat]))

    def serialized_calls(self):
        return [c.serialized for c in self.call_set.order_by("id")]

    def serialized_plays(self):
        return [p.serialized for p in self.play_set.order_by("id")]

    @property
    def calls(self):
        """All the calls in this hand, in chronological order."""
        return self.call_set.order_by("id")

    @property
    def _seat_cycle_starting_with_dealer(self):
        seat_cycle = Seat.cycle()
        while True:
            s = next(seat_cycle)

            # The first call is made by dealer.
            if s.lho().value == self.board.dealer:
                return seat_cycle

    @property
    def annotated_calls(self) -> Iterable[tuple[Seat, Call]]:
        return list(
            zip(
                self._seat_cycle_starting_with_dealer,
                self.calls.all(),
            ),
        )

    @property
    def last_annotated_call(self) -> tuple[Seat, Call]:
        call = self.call_set.order_by("-id").first()
        assert call is not None
        return (next(self._seat_cycle_starting_with_dealer), call)

    @property
    def tricks(self) -> Iterator[TrickTuples]:
        return more_itertools.chunked(self.annotated_plays, 4)

    @property
    def current_trick(self) -> TrickTuples | None:
        # TODO -- this seems wasteful.  We're enumerating all the plays, starting at the first; then throwing away all
        # but the last.
        tricks = list(self.tricks)
        if not tricks:
            return None

        return tricks[-1]

    @property
    def annotated_plays(self) -> TrickTuples:
        flattened: TrickTuples = []

        for t in self.get_xscript().tricks:
            # Who won this trick?
            for p in t.plays:
                flattened.append(TrickTuple(seat=p.seat, card=p.card, winner=p.wins_the_trick))

        return flattened

    # This is meant for use by get_xscript; anyone else who wants to examine our plays should call that.
    @property
    def plays(self):
        return self.play_set.order_by("id")

    def _score_by_player(self, *, player: Player) -> int:
        fs = self.final_score()
        assert fs is not None

        if fs == 0:
            return 0

        letter = self.direction_letters_by_player[player]
        return fs.north_south_points if letter in "NS" else fs.east_west_points

    def matchpoints_for_partnership(self, *, one_player: Player) -> int:
        if one_player not in self.players():
            return 0

        our_score = self._score_by_player(player=one_player)

        matchpoints = 0

        for other_hand in self.board.hand_set.exclude(pk=self.pk):
            other_player = other_hand.players_by_direction_letter[
                self.direction_letters_by_player[one_player]
            ]
            # Two matchpoints for each inferior score, one for each equal score, zero for each superior score: American
            # Contract Bridge League, "Laws of Duplicate Bridge", 2017 Revised Authorized Edition, North American
            # Edition (American Contract Bridge League, 2017), ISBN 978-1-944201-10-4, Law 78A ("Methods of Scoring and
            # Conditions of Contest: Matchpoint Scoring"), p. 90.  A copy (downloaded from
            # http://web2.acbl.org/documentlibrary/play/Laws-of-Duplicate-Bridge.pdf) lives in
            # docs/Laws-of-Duplicate-Bridge.pdf.
            if our_score > other_hand._score_by_player(player=other_player):
                matchpoints += 2
            elif our_score == other_hand._score_by_player(player=other_player):
                matchpoints += 1

        return matchpoints

    def __str__(self) -> str:
        return f"{self.board}，牌桌 #{self.table_display_number}"

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["board", "North", "East", "South", "West"],
                name="%(app_label)s_%(class)s_a_board_can_be_played_only_once_by_four_players",
            ),
            models.UniqueConstraint(
                fields=["board", "table_display_number"],
                name="%(app_label)s_%(class)s_a_board_can_be_played_only_once_at_a_given_table",
            ),
        ]
        ordering = [
            "board__tournament__display_number",
            "table_display_number",
            "board__display_number",
        ]


@admin.register(Hand)
class HandAdmin(admin.ModelAdmin):
    list_display = ["board", "open_access", "is_abandoned"]
    list_filter = ["open_access"]


class CallManager(models.Manager):
    def create(self, *args, **kwargs) -> Call:
        h: Hand = kwargs["hand"]

        # Lock the hand's row so that a concurrent writer can't read the transcript between our read and our write.
        with transaction.atomic():
            Hand.objects.select_for_update().get(pk=h.pk)

            x: HandTranscript = h.get_xscript()

            c = libBid.deserialize(kwargs["serialized"])
            x.add_call(c)

            rv = super().create(*args, **kwargs)

            h._cache_set(x)

        if x.auction.status is Auction.PassedOut:
            h.is_complete = True
            h.save()

        return rv


class Call(ExportModelOperationsMixin("call"), TimeStampedModel):  # type: ignore[misc]
    id = models.BigAutoField(
        primary_key=True,
    )  # it's the default, but it can't hurt to be explicit.

    hand = models.ForeignKey(Hand, on_delete=models.CASCADE)

    serialized = models.CharField(  # type: ignore
        max_length=10,
        db_comment="A short string with which we can create a bridge.contract.Call object",
    )

    explanation = models.CharField(
        max_length=200,
        blank=True,
        default="",
        db_comment="Why the player made this call, e.g. from a bidding convention",
    )

    objects = CallManager()

    @property
    def libraryThing(self):
        return libBid.deserialize(self.serialized)

    def __str__(self) -> str:
        return str(self.libraryThing)


admin.site.register(Call)


class PlayManager(models.Manager):
    def create(self, *args, **kwargs) -> Play:
        """Only Hand.add_play_from_model_player may call me; the rest of y'all should call *that*."""
        h: Hand = kwargs["hand"]

        # Lock the hand's row so that a concurrent writer can't read the transcript between our read and our write.
        with transaction.atomic():
            Hand.objects.select_for_update().get(pk=h.pk)

            x: HandTranscript = h.get_xscript()

            card = libCard.deserialize(kwargs["serialized"])

            x.add_card(card)

            rv = super().create(*args, **kwargs)

            h._cache_set(x)

        if x.num_plays == 52:
            h.is_complete = True
            h.save()

        return rv


class Play(ExportModelOperationsMixin("play"), TimeStampedModel):  # type: ignore[misc]
    id = models.BigAutoField(
        primary_key=True,
    )  # it's the default, but it can't hurt to be explicit.

    hand = models.ForeignKey["Hand"](Hand, on_delete=models.CASCADE)

    serialized = models.CharField(  # type: ignore
        max_length=2,
        db_comment="A short string with which we can create a bridge.card.Card object",
    )

    objects = PlayManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["hand", "serialized"],
                name="%(app_label)s_%(class)s_a_card_can_be_played_only_once",
            ),
        ]

    @cached_property
    def seat(self) -> Seat:
        for trick_tuple in self.hand.annotated_plays:
            if self.serialized == trick_tuple.card.serialize():
                return trick_tuple.seat

        msg = f"Internal error, cannot find {self.serialized} in {[p.card for p in self.hand.annotated_plays]}"
        raise Exception(msg)


admin.site.register(Play)
