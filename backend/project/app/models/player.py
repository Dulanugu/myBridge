from __future__ import annotations

import contextlib
import json
import logging
import pickle
import random
import re
from typing import TYPE_CHECKING

from dirtyfields import DirtyFieldsMixin  # type: ignore [import-untyped]
from django.contrib import admin, auth
from django.contrib.contenttypes.fields import GenericRelation
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models, transaction
from django.db.models.query import QuerySet
from django.utils.functional import cached_property
from django_eventstream import send_event  # type: ignore [import-untyped]
from django_extensions.db.models import TimeStampedModel  # type: ignore [import-untyped]
from faker import Faker
from faker.exceptions import UniquenessException

from app import rules
from app.sse_channels import SSEChannels
from app.sse_events import PartnershipEvent, SSEEventTypes

from .board import Board
from .common import attribute_names
from .message import Message
from .playaz import WireCharacterProvider
from .types import PK_from_str

if TYPE_CHECKING:
    from .hand import Hand
    from .types import PK

logger = logging.getLogger(__name__)


JOIN = "partnerup"
SPLIT = "splitsville"


class PlayerManager(models.Manager):
    def prepop(self) -> QuerySet:
        amended_attr_names = [f"current_hand__{a}" for a in attribute_names]
        return Player.objects.select_related("current_hand", *amended_attr_names)

    def _update_redundant_fields(self):
        for instance in self.all():
            instance._update_redundant_fields()

    @staticmethod
    def _find_unused_username(prefix=""):
        fake = Faker()
        Faker.seed(0)
        fake.add_provider(WireCharacterProvider)

        # Try the short, pretty single names first; once they're all taken,
        # fall back to the much larger pool of double-barreled combinations so
        # we never run out.  We reseed to 0 above (deliberately) so names are
        # always generated in the same order.
        for generator in (fake.unique.playa, fake.unique.double_barreled_playa):
            try:
                while True:
                    # Ensure neither the prefixed, nor the unprefixed, version exists.
                    unprefixed_candidate = generator().lower()
                    candidates = [unprefixed_candidate, prefix + unprefixed_candidate]
                    if not auth.models.User.objects.filter(username__in=candidates).exists():
                        return candidates[-1]
            except UniquenessException:
                # This pool is exhausted; move on to the next (larger) one.
                continue

        msg = "Ran out of synthetic player names"
        raise RuntimeError(msg)

    def create_synthetic(self) -> Player:
        new_user = auth.models.User.objects.create_user(
            username=self._find_unused_username(prefix="_")
        )

        # Handy for hackin', but you don't want this active in prod
        ####################
        # logger.warning(f"Hard-coding known password for {new_user.username=}")
        # new_user.password = "pbkdf2_sha256$870000$2hIscex1sYiQd86rzIuNEb$C1t3fgjQJ00VLQA6H7Hg25GGjkyLc9CBfkzNTSbqYTU="
        # new_user.save()
        ####################

        return Player.objects.create(synthetic=True, allow_bot_to_play_for_me=True, user=new_user)

    def get_or_create_synthetic(self, **exclude_kwargs) -> tuple[Player, bool]:
        existing = (
            Player.objects.filter(synthetic=True, partner__isnull=True)
            .exclude(**exclude_kwargs)
            .first()
        )
        if existing is not None:
            return existing, False

        return self.create_synthetic(), True

    def get_from_user(self, user):
        return self.get(user=user)

    def get_by_name(self, name):
        return self.get(user__username=name)

    def currently_seated(self) -> models.QuerySet:
        return self.filter(current_hand__isnull=False)

    def create(self, *args, **kwargs) -> "Player":
        rv = super().create(*args, **kwargs)
        rv.last_action = (rv.created, "joined")
        rv.save(update_fields=["last_action"])
        return rv


class PlayerException(Exception):
    pass


class TooManyBots(PlayerException):
    pass


class PartnerException(PlayerException):
    pass


class Player(DirtyFieldsMixin, TimeStampedModel):
    objects = PlayerManager()

    user = models.OneToOneField(
        auth.models.User,
        on_delete=models.CASCADE,
    )

    # TODO -- conceptually, this oughta be a OneToOneField, no?

    # On the other hand -- do I need this at all?  If our player is seated, then we can deduce his partner by seeing
    # who's sitting across from him.  But then if the partnership isn't seated, I'm outta luck.
    partner = models.ForeignKey["Player"](
        "Player", null=True, blank=True, on_delete=models.SET_NULL
    )

    allow_bot_to_play_for_me = models.BooleanField(default=False)
    synthetic = models.BooleanField(default=False)

    is_director = models.BooleanField(
        default=False,
        db_comment="May pause tournaments, adjust scores, and look at all four hands",
    )

    messages_for_me = GenericRelation(
        Message,
        related_query_name="player_recipient",
        content_type_field="recipient_content_type",
        object_id_field="recipient_object_id",
    )

    hands_by_board_cache: dict[Board, Hand]

    # This is redundant -- it could be computed from the transcript -- but keeping it here saves time by in effect
    # caching it.
    #
    # SET_NULL, never CASCADE: a Hand is a transient row (rooms, purges, admin deletes
    # and the tournament clock all remove them) while a Player is somebody's account.
    # CASCADE here once meant that deleting a tournament deleted the people sitting at
    # its tables.  Anything that removes a Hand must leave the account behind, with no
    # seat.
    current_hand = models.ForeignKey("Hand", on_delete=models.SET_NULL, null=True)

    # Also redundant.
    last_action = models.JSONField(
        blank=True,
        null=True,
        db_comment="Tuple: [timestamp, str].  The string values can be 'joined', 'logged in', 'called', 'played'",  # type: ignore [call-overload]
        encoder=DjangoJSONEncoder,
    )

    random_state = models.BinaryField(null=True)

    def _rng_seed_from_current_board(self) -> str:
        my_direction_name = None
        assert self.current_hand is not None

        for d in self.current_hand.direction_names:
            if self == getattr(self.current_hand, d):
                my_direction_name = d
                break

        assert my_direction_name is not None

        return json.dumps(
            (
                self.current_hand.board.tournament.display_number,
                self.current_hand.table_display_number,
                self.current_hand.board.display_number,
                my_direction_name,
            )
        )

    @contextlib.contextmanager
    def rng(self):
        rv = random.Random()

        if self.random_state is None:
            rv.seed(self._rng_seed_from_current_board())
            self.random_state = pickle.dumps(rv.getstate())

        rv.setstate(pickle.loads(self.random_state))
        yield rv
        self.random_state = pickle.dumps(rv.getstate())
        self.save()

    def _update_redundant_fields(self):
        import app.models

        for h in app.models.Hand.objects.filter(
            app.models.Hand.has_player(self), is_complete=False, abandoned_because__isnull=True
        ):
            for direction_name in attribute_names:
                if getattr(h, direction_name) == self:
                    self.current_hand = h
                    self.save(update_fields=["current_hand"])

    def controls_seat(self, *, seat: rules.Seat, right_this_second: bool) -> bool:
        # Take declarer & dummy into account.  This isn't all that complex, but I keep getting it wrong, so it needs to
        # be in one place, and tested.  Whether the viewer may *look* at a seat is a
        # different question, answered in app/visibility.py; that module's
        # `may_control_seat` wraps this method with the conditions the views add.

        hand = self.current_hand
        if hand is None:
            logger.info(
                "%s", f"{self.name} may not call or play now because they have no current hand."
            )
            return False

        # simple case: no dummy yet
        seats_by_player = {getattr(hand, s.name): set([s]) for s in rules.Seat}

        # Now update that dict, taking into account declarer & dummy
        if hand.play_set.count() >= 1:
            seats_by_player[hand.model_dummy] = set()
            seats_by_player[hand.model_declarer].add(hand.dummy.seat)

        rv = seat in seats_by_player[self]
        if right_this_second:
            rv = rv and seat == (hand.next_seat_to_play or hand.next_seat_to_call)
        return rv

    # *all* hands to which we've ever been assigned, regardless of whether they're complete or abandoned
    @property
    def hands_played(self) -> models.QuerySet:
        from app.models import Hand

        return Hand.objects.all().filter(Hand.has_player(self))

    @property
    def boards_played(self) -> models.QuerySet:
        return Board.objects.filter(pk__in=self.hands_played)

    def unseat_partnership(self, reason: str | None = None) -> None:
        with transaction.atomic():
            self._withdraw_partnership_from_tournament()
            for p in (self, getattr(self, "partner")):
                if p is not None and p.currently_seated:
                    p.abandon_my_hand(reason=reason)

    def _withdraw_partnership_from_tournament(self) -> None:
        """Note that we and our partner are done with the tournament we're playing in.

        Call this *before* abandoning the hand.  Abandoning can end the round, and the
        code that deals the next one reads these records to know whom not to seat; if we
        wrote them afterwards we'd already have been dealt back in.  It is also our last
        chance to see which tournament we were in, since abandoning clears
        `current_hand`.
        """
        import app.models

        pair = [p for p in (self, getattr(self, "partner", None)) if p is not None]

        for p in pair:
            if (h := p.current_hand) is not None:
                app.models.TournamentWithdrawal.objects.withdraw(
                    tournament=h.board.tournament, players=pair
                )
                return

    def abandon_my_hand(self, reason: str | None = None, advance_round: bool = True) -> None:
        """Get up from our current hand, marking it abandoned unless it is already finished.

        Finishing a hand does not set `self.current_hand` back to None: it goes on
        pointing at the hand we just finished until `HandManager.create` seats us at
        another one.  A pair who have played all the boards at their table, while another
        table is still going, sit in that state until the round ends.  Stamping
        `abandoned_because` on a hand in that state would contradict the score we display
        for it, so if the hand is complete we leave it alone and only stop pointing at
        it.

        Abandoning a hand gets all four players up, not just us: the other three can't
        play it either, and leaving them pointed at it would make `HandManager.create`
        refuse to seat them in the next round.

        Pass `advance_round=False` when abandoning as part of ending the tournament, so
        that we don't start a round that nobody is going to play.
        """
        with transaction.atomic():
            if (h := self.current_hand) is None:
                return

            if h.is_complete:
                logger.debug(
                    "%s",
                    f"{self} ({id(self)}) is getting up from hand {h} ({h=}), which is complete, so it is not abandoned",
                )
                self.current_hand = None
                self.save()
                return

            h.abandoned_because = reason or f"{self.name} left"
            h._clear_bot_flags()
            h.save()

            logger.debug(
                "%s",
                f"{self} ({id(self)}) abandoned hand {h} ({h=}) because {h.abandoned_because}",
            )

            Player.objects.filter(current_hand=h).update(current_hand=None, random_state=None)
            self.current_hand = None
            self.save()

        if advance_round:
            tournament = h.board.tournament
            # Write down the rest of this table's round before moving on, so that the
            # pair left sitting there get credit for the boards they were denied.
            tournament.record_boards_this_table_will_not_play(hand=h)
            # The round may have been waiting on nothing but this hand.
            tournament.maybe_advance_round()

    @property
    def event_HTML_hand_channel(self):
        return SSEChannels.player_html_hand(self.pk)

    @staticmethod
    def player_pk_from_event_HTML_hand_channel(cn: str) -> PK | None:
        if (m := re.match(r"player:html:(?:hand|chat):(?P<player_id>.*)", cn)) is not None:
            return PK_from_str(m.groups()[0])

        return None

    @property
    def event_JSON_hand_channel(self):
        return SSEChannels.player_json(self.pk)

    @staticmethod
    def player_pk_from_event_JSON_hand_channel(cn: str) -> PK | None:
        if (m := re.match(r"player:json:(?P<player_id>.*)", cn)) is not None:
            return PK_from_str(m.groups()[0])

        return None

    @property
    def bot_checkbox_channel(self):
        return SSEChannels.player_bot_checkbox(self.pk)

    @staticmethod
    def player_pk_from_bot_checkbox_channel(cn: str) -> PK | None:
        if (m := re.match(r"player:bot-checkbox:(?P<player_id>.*)", cn)) is not None:
            return PK_from_str(m.groups()[0])

        return None

    def toggle_bot(self) -> None:
        with transaction.atomic():
            self.allow_bot_to_play_for_me = not self.allow_bot_to_play_for_me
            self.save()

    def save(self, *args, **kwargs) -> None:
        # The bot-checkbox / bot-setting SSE fan-out for an allow_bot or
        # current_hand change now lives in app.broadcast.broadcast_player_change,
        # driven by the app_player UPDATE trigger.
        self._check_synthetic()
        if self.current_hand is None:
            self.random_state = None
        super().save(*args, **kwargs)

    def _check_synthetic(self) -> None:
        if not self.pk:
            return
        original = Player.objects.get(pk=self.pk)
        if self.synthetic != original.synthetic:
            raise ValidationError("The 'synthetic' field cannot be changed.")

    def libraryThing(self) -> rules.Player:
        direction_name = self.current_direction()

        if direction_name is None:
            msg = f"{self} is not seated, so cannot be converted to a bridge-library Player"
            raise PlayerException(msg)

        return rules.Player(
            seat=rules.Seat(direction_name[0].upper()),
            name=self.name,
        )

    @property
    def is_dummy(self) -> bool:
        """Return True if this player is currently dummy in their active hand."""
        if self.current_hand is None:
            return False
        return self.current_hand.model_dummy == self

    @property
    def effective_allow_bot_to_play_for_me(self) -> bool:
        """Return the effective bot setting for this player.

        If this player is dummy, returns the declarer's setting (since declarer controls dummy).
        Otherwise, returns this player's own setting.
        """
        if self.is_dummy and self.current_hand and self.current_hand.model_declarer:
            return self.current_hand.model_declarer.allow_bot_to_play_for_me
        return self.allow_bot_to_play_for_me

    @property
    def looking_for_partner(self):
        return self.partner is None

    @property
    def is_oauth_verified(self) -> bool:
        """
        Returns True if this player signed up via OAuth (e.g., Google).

        OAuth users have been verified by a third-party provider (Google verifies
        email, phone number, etc.), which provides a higher level of trust than
        anonymous signups. Use this to restrict privileged features like chat to
        reduce abuse potential.
        """
        return self.user.socialaccount_set.exists()  # type: ignore [attr-defined]

    def _send_partnership_messages(self, *, action, old_partner_pk=None):
        if action == JOIN:
            # Creating the lobby message is enough; the app_message trigger drives
            # its broadcast (see docs/README.listen-notify.md).
            Message.create_lobby_message(
                from_player=self,
                message=f"Partnered with {self.partner.name}",
            )

        # This one broadcast stays inline, unlike the rest (see
        # docs/README.listen-notify.md). It doesn't fit the trigger model: a SPLIT
        # needs the *old* partner's pk, which the commit-time payload deliberately
        # doesn't carry, and a partnership change updates both players' rows, so a
        # partner_id-driven trigger would fire it twice. Nothing subscribes to
        # PARTNERSHIPS today, so there's no payoff to forcing it either.
        #
        # We always send two arrays, even though one is empty, for consistent
        # client-side handling.
        if action == SPLIT:
            event_data = PartnershipEvent(split=[old_partner_pk, self.pk], joined=[])
        else:
            event_data = PartnershipEvent(split=[], joined=[self.partner.pk, self.pk])

        send_event(
            channel=SSEChannels.PARTNERSHIPS,
            event_type=SSEEventTypes.PARTNERSHIPS,
            data=event_data.to_dict(),
        )

    def partner_with(self, other):
        with transaction.atomic():
            if self.partner not in (None, other):
                msg = f"Cannot partner with {other.name=} cuz I'm already partnered with {self.partner.name=}"
                raise PartnerException(
                    msg,
                )
            if other.partner not in (None, self):
                msg = f"Cannot partner {other=} with {self=} cuz they are already partnered with {other.partner=}"
                raise PartnerException(
                    msg,
                )

            self.partner = other
            other.partner = self

            self.save()
            other.save()
            self._send_partnership_messages(action=JOIN)

    def break_partnership(self):
        with transaction.atomic():
            if self.partner is None:
                msg = "Cannot break up with partner 'cuz we don't *have* a partner"
                raise PartnerException(
                    msg,
                )

            if self.partner.partner is None:
                msg = "Oh shit -- our partner doesn't have a partner"
                raise PartnerException(
                    msg,
                )

            logger.debug(
                "%s is calling it splits with their partner %s", self.name, self.partner.name
            )
            old_partner_pk = self.partner.pk

            import app.models

            evictees = app.models.TournamentSignup.objects.filter(player__in={self, self.partner})
            evicted_tournament_pks = set(evictees.values_list("tournament_id", flat=True))
            if not evictees:
                logger.debug(
                    "Neither %s nor %s were signed up for any tournaments; no TournamentSignups to delete",
                    self.name,
                    self.partner.name,
                )
            else:
                logger.debug(
                    "About to remove %s",
                    ", ".join(
                        [
                            f"{su.player.name} from signups for t#{su.tournament.display_number}"
                            for su in evictees
                        ]
                    ),
                )
                evictees.delete()

            # The pairs in those events just changed, so any cached movement is stale.
            for old_tournament in app.models.Tournament.objects.filter(
                pk__in=evicted_tournament_pks
            ):
                old_tournament.invalidate_movement_cache()

            self._withdraw_partnership_from_tournament()

            self.partner.partner = None
            self.partner.abandon_my_hand()
            self.partner.save(update_fields=["partner"])

            self.partner = None
            self.abandon_my_hand()  # superfluous, but harmless
            self.save(update_fields=["partner"])

        self._send_partnership_messages(action=SPLIT, old_partner_pk=old_partner_pk)

    @property
    def currently_seated(self) -> bool:
        return self.current_hand is not None

    def is_my_turn_to_interact(self) -> bool:
        if not self.currently_seated or self.current_hand is None:
            return False

        return self.controls_seat(
            seat=self.current_hand.next_seat_to_call, right_this_second=True
        ) or self.controls_seat(seat=self.current_hand.next_seat_to_play, right_this_second=True)

    def current_hand_and_direction(self) -> tuple[Hand, str] | None:
        """The string is a capitalized word, like "East"."""
        if self.current_hand is not None:
            return self.current_hand, self.current_direction(current_hand=self.current_hand)

        return None

    def current_direction(self, current_hand: Hand | None = None) -> str | None:
        """A whole, capitalized, word like 'East'"""
        if current_hand is None:
            current_hand = self.current_hand

        if current_hand is None:
            return None

        for d in attribute_names:
            if getattr(current_hand, d) == self:
                return d

        raise Exception(
            "%s", f"Oy! {self} has {current_hand=} but none of {attribute_names} are us?"
        )

    def dealt_cards(self) -> list[rules.Card]:
        ch = self.current_hand_and_direction()

        if ch is None:
            msg = f"{self} is not seated, so has no cards"
            raise PlayerException(msg)

        current_hand, direction_name = ch
        return current_hand.board.cards_for_direction_string(direction_name)

    def cache_get(self, *, board: Board) -> Hand | None:
        cache = getattr(self, "hands_by_board_cache", {})
        return cache.get(board)

    def cache_set(self, *, board: Board, hand: Hand) -> None:
        cache = getattr(self, "hands_by_board_cache", {})
        cache[board] = hand
        setattr(self, "hands_by_board_cache", cache)

    def hand_at_which_we_played_board(self, board: Board) -> Hand | None:
        if (hit := self.cache_get(board=board)) is not None:
            return hit

        rv: Hand | None = self.hands_played.filter(board=board).first()
        if rv is not None:
            self.cache_set(board=board, hand=rv)
        return rv

    def has_seen_board_at(self, board: Board, seat: rules.Seat) -> bool:
        return board in self.boards_played.all()

    @cached_property
    def name(self):
        return self.user.username

    def create_synthetic_partner(self) -> Player:
        with transaction.atomic():
            if self.partner is not None:
                return self.partner

            # Reuse an idle bot before minting a new one.  Practice hands leave their
            # bots unpartnered, so without this the pool grows on every hand and the
            # old guard ("raise if any idle synth exists") made room creation fail
            # once the first practice hand had ended.
            import app.models

            seated_in_rooms = app.models.RoomSeat.objects.filter(
                tournament__completed_at__isnull=True
            ).exclude(player__isnull=True)
            new_player = (
                Player.objects.filter(
                    synthetic=True, partner__isnull=True, current_hand__isnull=True
                )
                # Never "reuse" ourselves: that is the one player who cannot be our
                # partner (the DB has a cant_be_own_partner constraint too).
                .exclude(pk=self.pk)
                # Nor a bot somebody has already put in a room: taking it away would
                # leave that room one player short.
                .exclude(pk__in=seated_in_rooms.values_list("player_id", flat=True))
                .order_by("pk")
                .first()
            )
            if new_player is None:
                new_player = Player.objects.create_synthetic()

            new_player.partner = self
            self.partner = new_player
            self.save()
            new_player.save()
            return self.partner

    class Meta:
        ordering = ["user__username"]
        constraints = [
            models.CheckConstraint(  # type: ignore [call-arg]
                name="%(app_label)s_%(class)s_cant_be_own_partner",
                condition=models.Q(partner__isnull=True) | ~models.Q(partner_id=models.F("id")),
            ),
            models.CheckConstraint(
                name="synthetic_players_must_allow_bot_to_play_for_them",
                condition=models.Q(synthetic=False) | models.Q(allow_bot_to_play_for_me=True),
            ),  # type: ignore [call-arg]
            models.CheckConstraint(
                name="random_state_is_set_only_when_seated",
                condition=~(
                    models.Q(current_hand__isnull=True) & models.Q(random_state__isnull=False)
                ),
            ),  # type: ignore [call-arg]
        ]

    def __repr__(self) -> str:
        return f"modelPlayer{vars(self)}"

    def __str__(self):
        return self.name


class PartnershipInvite(models.Model):
    """Ask another player to be your partner; they accept or decline.

    Partnership changes both players, so one click must not do it to somebody else.
    Bots are the exception: they have nobody to ask, and ``player_detail_view`` partners
    with them directly.
    """

    from_player = models.ForeignKey(
        "Player", on_delete=models.CASCADE, related_name="partnership_invites_sent"
    )
    to_player = models.ForeignKey(
        "Player", on_delete=models.CASCADE, related_name="partnership_invites_received"
    )
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created"]
        constraints = [
            models.UniqueConstraint(
                fields=["from_player", "to_player"],
                name="%(app_label)s_%(class)s_one_invite_per_direction",
            ),
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_cant_invite_yourself",
                condition=~models.Q(from_player_id=models.F("to_player_id")),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.from_player} 邀请 {self.to_player} 搭档"


@admin.register(Player)
class PlayerAdmin(admin.ModelAdmin):
    list_display = ["name", "synthetic", "allow_bot_to_play_for_me", "is_director"]
    list_filter = ["is_director", "synthetic"]
