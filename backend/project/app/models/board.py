from __future__ import annotations

import hashlib
import logging
import os
import random
from typing import TYPE_CHECKING, Any

import more_itertools

# A "board" is a little tray with four slots, labeled "North", "East", "West", and "South".  The labels might be red,
# indicating that that pair is vulnerable; or not.  https://en.wikipedia.org/wiki/Board_(bridge) One of the four slots
# says "dealer" next to it.  In each slot are -- you guessed it -- 13 cards.  The board is thus a pre-dealt hand.
from django.conf import settings
from django.contrib import admin
from django.db import models, transaction

import app.zh
from app.rules import Card, Seat

from .common import PRACTICE_BOARD_GROUP, SEAT_CHOICES

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager

    from app.models import Tournament

logger = logging.getLogger(__name__)


def get_rng_from_seeds(*seed_args: bytes) -> random.Random:
    rv = random.Random()
    h = hashlib.sha256()
    for arg in seed_args:
        h.update(arg)

    rv.seed(int.from_bytes(h.digest()))
    return rv


def board_attributes_from_display_number(
    *,
    display_number: int,
    rng_seeds: list[bytes],
) -> dict[str, Any]:
    assert display_number > 0, f"{display_number=} should be > 0"

    disp_mod_16 = display_number % 16
    dealer = "NESW"[(disp_mod_16 - 1) % 4]
    only_ns_vuln = disp_mod_16 in (2, 5, 12, 15)
    only_ew_vuln = disp_mod_16 in (0, 3, 6, 9)
    all_vuln = disp_mod_16 in (4, 7, 10, 13)

    def deserialize_hand(cards: list[Card]) -> str:
        # sorted only so that they look purty in the Admin site.
        return "".join([c.serialize() for c in sorted(cards)])

    rng = get_rng_from_seeds(*rng_seeds)
    deck = Card.deck()
    rng.shuffle(deck)

    north_cards = deserialize_hand(deck[0:13])
    east_cards = deserialize_hand(deck[13:26])
    south_cards = deserialize_hand(deck[26:39])
    west_cards = deserialize_hand(deck[39:52])

    return {
        "ns_vulnerable": only_ns_vuln or all_vuln,
        "ew_vulnerable": only_ew_vuln or all_vuln,
        "dealer": dealer,
        "display_number": display_number,
        "north_cards": north_cards,
        "east_cards": east_cards,
        "south_cards": south_cards,
        "west_cards": west_cards,
    }


class BoardManager(models.Manager):
    def nicely_ordered(self) -> models.QuerySet:
        return self.order_by("tournament", "display_number")

    def get_or_create_from_display_number(
        self, *, display_number: int, tournament: Tournament, group: str
    ) -> tuple[Board, bool]:
        assert len(group) == 1
        # A tournament freezes the deals it was created with, so that editing the
        # pool afterwards cannot quietly change a competition.  Older tournaments
        # (and boards beyond the frozen range) fall back to the pool, then to a
        # deterministic deal.
        frozen = None
        if tournament.board_deals:
            frozen = next(
                (
                    deal
                    for deal in tournament.board_deals
                    if deal.get("display_number") == display_number
                ),
                None,
            )
        if frozen is not None:
            defaults = {
                "display_number": display_number,
                "dealer": frozen["dealer"],
                "ns_vulnerable": frozen["ns_vulnerable"],
                "ew_vulnerable": frozen["ew_vulnerable"],
                "north_cards": frozen["north_cards"],
                "east_cards": frozen["east_cards"],
                "south_cards": frozen["south_cards"],
                "west_cards": frozen["west_cards"],
            }
        else:
            pre_dealt = PreDealtBoard.objects.filter(number=display_number).first()
            if pre_dealt is not None:
                defaults = {
                    "display_number": display_number,
                    "dealer": pre_dealt.dealer,
                    "ns_vulnerable": pre_dealt.ns_vulnerable,
                    "ew_vulnerable": pre_dealt.ew_vulnerable,
                    "north_cards": pre_dealt.north_cards,
                    "east_cards": pre_dealt.east_cards,
                    "south_cards": pre_dealt.south_cards,
                    "west_cards": pre_dealt.west_cards,
                }
            else:
                defaults = board_attributes_from_display_number(
                    display_number=display_number,
                    rng_seeds=[
                        str(display_number).encode(),
                        str(tournament.pk).encode(),
                        settings.SECRET_KEY.encode(),
                    ],
                )

        defaults["group"] = group

        return self.get_or_create(
            defaults=defaults, tournament=tournament, display_number=display_number
        )


def freeze_deals(
    *, tournament: "Tournament", first_board_number: int, count: int
) -> list[dict]:
    """The deals a new event will play, frozen now.

    Pool boards are used where the pool has that number; numbers the pool lacks get
    the usual deterministic deal, so an event created while the pool was empty keeps
    the boards it was created with even after an administrator fills the pool.
    """
    pool = {board.number: board for board in PreDealtBoard.objects.all()}
    deals = []
    for number in range(first_board_number, first_board_number + count):
        pool_board = pool.get(number)
        if pool_board is not None:
            deals.append(
                {
                    "display_number": number,
                    "dealer": pool_board.dealer,
                    "ns_vulnerable": pool_board.ns_vulnerable,
                    "ew_vulnerable": pool_board.ew_vulnerable,
                    "north_cards": pool_board.north_cards,
                    "east_cards": pool_board.east_cards,
                    "south_cards": pool_board.south_cards,
                    "west_cards": pool_board.west_cards,
                }
            )
        else:
            attrs = board_attributes_from_display_number(
                display_number=number,
                rng_seeds=[
                    str(number).encode(),
                    str(tournament.pk).encode(),
                    settings.SECRET_KEY.encode(),
                ],
            )
            deals.append(attrs)
    return deals


def pool_numbers() -> list[int]:
    return list(PreDealtBoard.objects.order_by("number").values_list("number", flat=True))


class PreDealtBoardManager(models.Manager):
    def generate(self, count: int) -> list["PreDealtBoard"]:
        """Make `count` fresh random boards, numbered after the highest one."""
        assert 1 <= count <= 100, count
        last = self.aggregate(models.Max("number"))["number__max"] or 0
        made: list[PreDealtBoard] = []
        for offset in range(1, count + 1):
            number = last + offset
            attrs = board_attributes_from_display_number(
                display_number=number, rng_seeds=[os.urandom(16)]
            )
            attrs.pop("display_number")
            made.append(self.create(number=number, **attrs))
        return made

    def renumber(self) -> None:
        """Compact the numbering to 1..N after a deletion, so no holes remain."""
        with transaction.atomic():
            # Ascending order is what makes this safe: each board moves to a position
            # no higher than where it started, and any board that used to sit there
            # has already been moved further down in an earlier step.
            for position, board in enumerate(self.order_by("number"), start=1):
                if board.number == position:
                    continue
                board.number = position
                board.save(update_fields=["number"])


_RANK_ORDER = "AKQJT98765432"


class PreDealtBoard(models.Model):
    """A board an administrator dealt ahead of time, for tournaments to play.

    Tournaments copy the deal when they create their own `Board` row, so deleting one
    of these never disturbs a competition that has already started.
    """

    number = models.PositiveSmallIntegerField(unique=True)
    dealer = models.CharField(max_length=1)
    ns_vulnerable = models.BooleanField(default=False)
    ew_vulnerable = models.BooleanField(default=False)

    north_cards = models.CharField(max_length=26)
    east_cards = models.CharField(max_length=26)
    south_cards = models.CharField(max_length=26)
    west_cards = models.CharField(max_length=26)

    created_at = models.DateTimeField(auto_now_add=True)

    objects = PreDealtBoardManager()

    class Meta:
        ordering = ["number"]

    def __str__(self) -> str:
        return f"第 {self.number} 副"

    def vulnerability_string(self) -> str:
        return app.zh.vulnerability_text(
            ns_vulnerable=self.ns_vulnerable, ew_vulnerable=self.ew_vulnerable
        )

    @property
    def fancy_dealer(self) -> str:
        return app.zh.seat_text(self.dealer)

    @staticmethod
    def _format_hand(cards: str) -> str:
        by_suit: dict[str, list[str]] = {suit: [] for suit in "♠♥♦♣"}
        for offset in range(0, len(cards), 2):
            by_suit[cards[offset]].append(cards[offset + 1])
        return " ".join(
            suit + ("".join(sorted(ranks, key=_RANK_ORDER.index)) or "—")
            for suit, ranks in by_suit.items()
        )

    @property
    def north_text(self) -> str:
        return self._format_hand(self.north_cards)

    @property
    def east_text(self) -> str:
        return self._format_hand(self.east_cards)

    @property
    def south_text(self) -> str:
        return self._format_hand(self.south_cards)

    @property
    def west_text(self) -> str:
        return self._format_hand(self.west_cards)


class Board(models.Model):
    if TYPE_CHECKING:
        from app.models import Hand

        hand_set = RelatedManager[Hand]()

    display_number = models.SmallIntegerField()

    # TODO vulnerabilities and dealer could be"GeneratedField"s, based on display_number
    ns_vulnerable = models.BooleanField()
    ew_vulnerable = models.BooleanField()
    dealer = models.CharField(db_comment="""corresponds to bridge library's "direction" """)  # type: ignore

    north_cards = models.CharField(max_length=26)
    east_cards = models.CharField(max_length=26)
    south_cards = models.CharField(max_length=26)
    west_cards = models.CharField(max_length=26)

    from app.models.tournament import Tournament

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE)
    group = models.CharField(
        max_length=1,
        db_comment=""" A, B, C &c """,  # type: ignore [call-overload]
    )

    objects = BoardManager()

    def was_played_at_table(self, *, table_display_number: int) -> models.QuerySet:
        qs = self.hand_set.filter(table_display_number=table_display_number)
        return qs

    def will_be_played_again(self) -> bool:
        if self.tournament.is_complete:
            return False

        # 练习局的牌只打一次，而且它没有赛制（也就没有 movement）可查。
        if self.group == PRACTICE_BOARD_GROUP:
            return False

        # How many *complete* hands include this board?
        num_completed_hands = self.hand_set.filter(board=self, is_complete=True).count()
        # If that number == the number of tables in this tournament, then no
        # otherwise yes
        mvmt = self.tournament.get_movement()
        return num_completed_hands < len(mvmt.table_settings_by_zb_table_number)

    def has_only_one_table(self) -> bool:
        """Will this board only ever be played at one table?

        A private room has a single table, so *watching* a board that is still being
        played there cannot tip off anybody who is about to face it.  That is a
        different question from `will_be_played_again`, which is about the movement
        and is what keeps a live hand interactive for the people playing it.
        """
        if self.group == PRACTICE_BOARD_GROUP:
            return True
        if self.tournament.is_complete:
            return True

        mvmt = self.tournament.get_movement()
        return len(mvmt.table_settings_by_zb_table_number) <= 1

    def save(self, *args, **kwargs):
        assert isinstance(self.north_cards, str), f"Those bastards!! {self.north_cards=}"
        assert (
            len(self.north_cards)
            == len(self.south_cards)
            == len(self.east_cards)
            == len(self.west_cards)
            == 26
        ), f"why no cards {vars(self)}"

        return super().save(*args, **kwargs)

    @property
    def fancy_dealer(self):
        return SEAT_CHOICES[self.dealer]

    @property
    def hand_strings_by_direction_letter(self) -> dict[str, str]:
        return {
            Seat.NORTH.value: self.north_cards,
            Seat.EAST.value: self.east_cards,
            Seat.SOUTH.value: self.south_cards,
            Seat.WEST.value: self.west_cards,
        }

    def cards_for_direction_letter(self, direction_letter: str) -> list[Card]:
        assert direction_letter in "NESW"
        return self.cards_for_seat(Seat(direction_letter))

    def cards_for_direction_string(self, direction_str: str) -> list[Card]:
        assert direction_str in [s.name for s in Seat]
        return self.cards_for_seat(Seat(direction_str[0].upper()))

    def cards_for_seat(self, seat: Seat) -> list[Card]:
        card_string = self.hand_strings_by_direction_letter[seat.value]
        return [Card.deserialize("".join(c)) for c in more_itertools.chunked(card_string, 2)]

    # Who may see which of these cards, and when, is decided in app/visibility.py --
    # not here, and not in the views. `can_see_cards_at`, `what_can_they_see` and
    # `relationship_to` used to live at this spot; they are now
    # `app.visibility.may_see_cards`, `card_visibility_level` and
    # `board_relationship`.

    def short_string(self) -> str:
        return f"第{self.tournament.display_number}场 第{self.display_number}副"

    def vulnerability_string(self) -> str:
        return app.zh.vulnerability_text(
            ns_vulnerable=self.ns_vulnerable, ew_vulnerable=self.ew_vulnerable
        )

    def __repr__(self) -> str:
        group_string = ""
        if self.group is not None:
            group_string = f"group {self.group}"
        return f"<Board #{self.display_number} {group_string} t#{self.tournament.display_number} pk={self.pk}>"

    def __str__(self) -> str:
        return f"{self.short_string()}，{self.vulnerability_string()}，{app.zh.seat_text(self.dealer)}家发牌"

    class Meta:
        constraints = [
            models.CheckConstraint(  # type: ignore[call-arg]
                name="%(app_label)s_%(class)s_dealer_must_be_compass_letter",
                condition=models.Q(dealer__in="NESW"),
            ),
            models.UniqueConstraint(  # type: ignore[call-arg]
                name="%(app_label)s_%(class)s_display_number_unique_per_tournament",
                fields=["display_number", "tournament_id"],
            ),
        ]


admin.site.register(Board)
