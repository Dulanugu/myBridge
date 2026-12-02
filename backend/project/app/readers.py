"""Read-only queries, extracted from the models and views.

In the spirit of https://www.django-rapid-architecture.org/, "readers" live here
rather than on the models or in the views: each function retrieves and shapes data
and returns it, with no side effects. Views, the bot API, management commands and
tests can all call these directly.

Dependencies point one way: readers import from models, never the reverse.
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import json
from collections.abc import Iterable
from typing import Any

import app.ai_bot
import app.models
import app.models.common
import app.models.hand
import app.zh
import app.visibility
from app.models.utils import assert_type
from bridge.card import Card as libCard
from bridge.card import Suit as libSuit
from bridge.seat import Seat


@dataclasses.dataclass
class SuitHolding:
    """Given the state of the play, can one of these cards be played?  "Yes" if the xscript says we're the current
    player, and if all the cards_by_suit are "legal_cards" according to the xscript.

    Note that either all our cards are legal_cards, or none are.

    """

    legal_now: bool

    cards_of_one_suit: list[libCard]


@dataclasses.dataclass
class AllFourSuitHoldings:
    spades: SuitHolding
    hearts: SuitHolding
    diamonds: SuitHolding
    clubs: SuitHolding

    """The textual summary is redundant, in that it summarizes what's present in the four SuitHoldings.  It's for when
    the view is displaying an opponent's hand -- obviously the player doesn't get to see the cards; instead they see a
    message like "12 cards".

    """

    textual_summary: str

    @property
    def this_hands_turn_to_play(self) -> bool:
        for suit_name in ("spades", "hearts", "clubs", "diamonds"):
            holding = getattr(self, suit_name)

            if holding.legal_now:
                return True
        return False

    def items(self) -> Iterable[tuple[libSuit, SuitHolding]]:
        for suitname, suit_value in libSuit.__members__.items():
            holding = getattr(self, suitname.lower())
            yield (suit_value, holding)


@dataclasses.dataclass
class DisplaySkeleton:
    holdings_by_seat: dict[Seat, AllFourSuitHoldings]

    def items(self) -> Iterable[tuple[Seat, AllFourSuitHoldings]]:
        return self.holdings_by_seat.items()

    def __getitem__(self, seat: Seat) -> AllFourSuitHoldings:
        assert_type(seat, Seat)
        return self.holdings_by_seat[seat]


def get_display_skeleton(*, hand: app.models.Hand, as_dealt: bool = False) -> DisplaySkeleton:
    """A simplified representation of the hand, with all the attributes "filled in" -- about halfway between the model and the view.

    This holds *every* seat's cards and knows nothing about who is looking, so a
    caller that renders it must ask `app.visibility.may_see_cards` per seat first.
    """
    xscript = hand.get_xscript()
    whose_turn_is_it = None

    if xscript.auction.found_contract:
        whose_turn_is_it = xscript.next_seat_to_play()

    rv = {}
    # xscript.legal_cards tells us which cards are legal for the current player.
    for seat, cards in hand.current_cards_by_seat(as_dealt=as_dealt).items():
        assert_type(seat, Seat)

        cards_by_suit = collections.defaultdict(list)
        for c in cards:
            cards_by_suit[c.suit].append(c)

        kwargs = {}

        for suit in libSuit:
            legal_now = False
            if seat == whose_turn_is_it:
                legal_now = any(
                    c in xscript.legal_cards(some_cards=list(cards)) for c in cards_by_suit[suit]
                )

            kwargs[suit.name().lower()] = SuitHolding(
                cards_of_one_suit=cards_by_suit[suit],
                legal_now=legal_now,
            )

        rv[seat] = AllFourSuitHoldings(
            **kwargs,
            textual_summary=f"{len(cards)} cards",
        )
    return DisplaySkeleton(holdings_by_seat=rv)


def get_annotated_tricks(hand: app.models.Hand) -> list[dict[str, Any]]:
    """Return each completed trick of `hand`, annotated for display.

    Based on "Bridge Writing Style Guide by Richard Pavlicek.pdf" (page 5): a card
    after the first is shown as a bare rank unless it changed suit, the winning
    seat is identified, and the trick is flagged for the NS / EW side.
    """
    xscript = hand.get_xscript()

    annotated = []
    for t_index, t in enumerate(xscript.tricks):
        plays = []
        winning_seat = "?"

        for p_index, p in enumerate(t.plays):
            if p_index == 0:
                led_suit = p.card.suit
                leading_seat = p.seat

            if p.wins_the_trick:
                winning_seat = p.seat.value

            plays.append(
                {
                    "card": p.card if p_index == 0 or p.card.suit != led_suit else p.card.rank,
                    "wins_the_trick": p.wins_the_trick,
                },
            )

        annotated.append(
            {
                "seat": leading_seat.name[0],
                "number": t_index + 1,
                "plays": plays,
                "ns": winning_seat in "NS",
                "ew": winning_seat in "EW",
            }
        )

    return annotated


# The summary is phrased in terms of the player if they have seen (at least some
# of) the board already; otherwise we (arbitrarily) summarize in terms of North.
def get_hand_summary(
    *, hand: app.models.Hand, as_viewed_by: app.models.Player | None
) -> tuple[str, str | int]:
    """Return a (description, score) summary of `hand` from a viewer's perspective."""
    if as_viewed_by is None:
        if not hand.tournament.is_complete:
            return "请问你是哪位？", "-"

    if as_viewed_by is not None:
        if app.visibility.card_visibility_level(
            board=hand.board, viewer=as_viewed_by
        ) is not app.visibility.CardVisibility.everything and as_viewed_by.pk not in {
            p.pk for p in hand.players_by_direction_letter.values()
        }:
            return (
                f"抱歉，{as_viewed_by}，你还没有打完 {hand.board.short_string()}，等打完再看吧",
                "-",
            )

    auction_status = hand.get_xscript().auction.status

    if auction_status is hand.auction.Incomplete:
        return "叫牌未完成", "-"

    if auction_status is hand.auction.PassedOut:
        return "四家不叫", 0

    total_score: int | str = "-"

    my_seat_letter = "N"

    if as_viewed_by is not None:
        if (direction := hand.direction_letters_by_player.get(as_viewed_by)) is not None:
            my_seat_letter = direction

    fs = hand.get_xscript().final_score()

    if fs is None:
        trick_summary = (
            "比赛已结束" if hand.tournament.is_complete else "仍在进行中"
        )
    elif fs == 0:
        total_score = 0
        trick_summary = "四家不叫"
    else:
        trick_summary = app.zh.trick_summary_text(fs.trick_summary)

        if my_seat_letter in "NS":
            total_score = fs.north_south_points or -fs.east_west_points
        else:
            total_score = fs.east_west_points or -fs.north_south_points

    return (f"{app.zh.auction_status(auction_status)}：{trick_summary}", total_score)


def get_board_archive_hands(
    *, board: app.models.Board, as_viewed_by: app.models.Player | None
) -> list[app.models.Hand]:
    """Every hand played on `board`, annotated for `as_viewed_by` and ranked by score.

    Each hand is decorated with `dis_my_hand`, `summary_for_this_viewer` and
    `score_for_this_viewer`, then sorted by score descending (non-numeric last).
    """
    annotated_hands: list[app.models.Hand] = []

    h: app.models.Hand
    for h in app.models.hand.enrich(board.hand_set.all()):
        h.dis_my_hand = False
        if as_viewed_by is not None and as_viewed_by.pk in h.player_pks():
            h.dis_my_hand = True
            as_viewed_by.cache_set(board=board, hand=h)

        h.summary_for_this_viewer, h.score_for_this_viewer = get_hand_summary(
            hand=h, as_viewed_by=as_viewed_by
        )

        annotated_hands.append(h)

    def numberify_score(s: int | str) -> float:
        if isinstance(s, str):
            return float("-inf")
        return s

    return sorted(
        annotated_hands,
        key=lambda s: numberify_score(s.score_for_this_viewer),
        reverse=True,
    )


def get_interaction_hint(
    *, hand: app.models.Hand, viewer: app.models.Player | None
) -> dict[str, str] | None:
    """One line telling the viewer what the table is waiting for, and from whom.

    `tone` is a bootstrap alert suffix: "success" when it is the viewer's move,
    "info" for spectator/明手 situations, "secondary" when they are just waiting.
    """
    if hand.is_abandoned:
        return {"text": "本局已作废。", "tone": "secondary"}
    if hand.is_complete:
        return {"text": "本局已结束，下面可以看到结果。", "tone": "secondary"}

    auction = hand.auction
    if auction.status is auction.Incomplete:
        caller = hand.player_who_may_call
        if viewer is not None and caller == viewer:
            if hand.board.group == app.models.common.PRACTICE_BOARD_GROUP:
                return {
                    "text": "轮到你叫牌：练习桌里电脑都不叫，你随便叫一个，叫完就由你来打。",
                    "tone": "success",
                }
            return {"text": "轮到你叫牌：挑一个叫品，或者点「不叫」。", "tone": "success"}
        if viewer is None:
            return {"text": "旁观中：别人正在叫牌。", "tone": "info"}
        if caller is None:
            return {"text": "等待叫牌。", "tone": "secondary"}
        return {"text": f"等待 {caller.name} 叫牌……", "tone": "secondary"}

    seat = hand.next_seat_to_play
    if seat is None:
        return {"text": "打牌已经结束，下面可以看到结果。", "tone": "secondary"}

    seat_letter = seat.value if hasattr(seat, "value") else str(seat)
    if viewer is None:
        return {"text": f"旁观中：轮到{app.zh.seat_text(seat_letter)}家出牌。", "tone": "info"}

    if viewer.is_dummy:
        return {
            "text": "你是明手：你的牌已经摊开，接下来的牌由庄家代你出。",
            "tone": "info",
        }

    controller = hand.player_who_controls_seat(seat, right_this_second=True)
    if controller is not None and controller == viewer:
        return {"text": "轮到你出牌：点一张牌打出。", "tone": "success"}

    return {"text": f"等待{app.zh.seat_text(seat_letter)}家出牌……", "tone": "secondary"}


def get_hint_for_player(player: app.models.Player) -> str:
    """Suggest the call or play `player` (or the seat they control) should make,
    using the same Claude-backed decision (with the same dumb-heuristic fallback)
    as app/management/commands/ai_bot.py -- see app.ai_bot.decide_call()/decide_play().
    """
    hand = player.current_hand
    if hand is None:
        return f"{player} 现在不在牌桌上"

    xscript = hand.get_xscript()
    ai_client = app.ai_bot.client_if_enabled()

    if player == hand.player_who_may_call:
        call_seat = Seat(hand.direction_letters_by_player[player])
        call, reason = app.ai_bot.decide_call(ai_client, xscript, call_seat)
        return f"如果是我，我会叫 {call}（{reason}）"

    # Only whoever controls the seat on turn may be told what to play. Note that
    # after the opening lead that includes declarer, who plays dummy's cards as
    # well as their own -- hence naming the seat rather than saying "you".
    if (seat := hand.next_seat_to_play) is not None:
        if hand.player_who_controls_seat(seat, right_this_second=True) == player:
            my_hand = xscript.dealt_cards_by_seat[seat]
            assert my_hand is not None, (
                f"{seat}'s own cards must be visible to whoever's asking for a hint"
            )
            already_played = {p.card for p in xscript.plays() if p.seat == seat}
            legal = xscript.legal_cards(some_cards=[c for c in my_hand if c not in already_played])
            card, reason = app.ai_bot.decide_play(ai_client, xscript, seat, legal)
            # Play has no explanation field of its own yet (unlike Call), so this
            # reason only ever reaches the hint text, never gets persisted.
            return f"如果我是{app.zh.seat_text(seat.value)}家，我会出 {card}（{reason}）"

    return "现在既不该你叫牌，也不该你出牌。"


def get_player_summary_by_name_or_pk(name_or_pk: str) -> dict[str, Any] | None:
    """Look up a player by username (preferred) or primary key.

    Returns a small JSON-friendly summary, or None if no such player exists.
    """
    player = app.models.Player.objects.filter(user__username=name_or_pk).first()
    if player is None:
        with contextlib.suppress(ValueError):
            player = app.models.Player.objects.filter(pk=name_or_pk).first()

    if player is None:
        return None

    current_hand = player.current_hand
    return {
        "pk": player.pk,
        "current_table_number": (
            current_hand.table_display_number if current_hand is not None else None
        ),
        "current_hand_pk": current_hand.pk if current_hand is not None else None,
        "name": player.name,
    }


def get_chat_disabled_explanation(
    *, sender: app.models.Player, recipient: app.models.Player
) -> str | None:
    """Explain why `sender` may not chat with `recipient`, or None if they may.

    Both players must have verified via Google OAuth. A player may always talk to
    themselves (if OAuth-verified), but neither party may be seated at a hand.
    """
    if not sender.is_oauth_verified:
        return "You must sign in with Google to use chat"
    if not recipient.is_oauth_verified:
        return f"{recipient.name} hasn't signed in with Google, so you can't chat with them"

    # You can always mumble to yourself ... if you're OAuthed.  (Otherwise you'd use my bridge server as your own
    # private cloud storage.)
    if sender == recipient:
        return None

    if recipient.current_hand_and_direction() is not None:
        return f"{recipient.name} is already seated"
    if sender.current_hand_and_direction() is not None:
        return f"You, {sender.name}, are already seated"

    return None


def player_has_played_hand(*, player: app.models.Player, hand: app.models.Hand) -> bool:
    """Whether `player` was one of the four seats at `hand`."""
    return hand in player.hands_played.all()


def get_xscript_updates(*, hand: app.models.Hand, num_calls: int, num_plays: int) -> Any:
    """Return the calls and plays added to `hand` since the caller's known counts."""
    return hand.get_xscript().whats_new(num_calls=num_calls, num_plays=num_plays)


def get_auction_display_with_explanations(
    hand: app.models.Hand,
) -> list[list[dict[str, str] | None]]:
    """The auction as a 2D table of cells, each with its HTML and its explanation.

    The shape follows the bridge library's `fancy_HTML_display`: one list per row,
    one cell per seat, None where that seat did not call. The explanations come
    from our own Call rows, in the order the calls were made.
    """
    html_rows = hand.auction.fancy_HTML_display()
    db_calls = list(hand.calls.all())

    result: list[list[dict[str, str] | None]] = []
    call_index = 0
    for row in html_rows:
        result_row: list[dict[str, str] | None] = []
        for cell in row:
            if cell is None:
                result_row.append(None)
            else:
                explanation = db_calls[call_index].explanation if call_index < len(db_calls) else ""
                cell_html = str(cell)
                for english, chinese in app.zh.CALLS.items():
                    cell_html = cell_html.replace(f">{english}<", f">{chinese}<")
                if cell_html.strip() in app.zh.CALLS:
                    cell_html = app.zh.CALLS[cell_html.strip()]
                result_row.append({"html": cell_html, "explanation": explanation})
                call_index += 1
        result.append(result_row)
    return result


def get_trick_counts_string(hand: app.models.Hand) -> str:
    """A display string of the tricks each side has won, e.g. `南北 3 · 东西 2`."""
    cc = collections.Counter([p.seat.value for p in hand.annotated_plays if p.winner])
    ns = cc["S"] + cc["N"]
    ew = cc["E"] + cc["W"]
    return f"南北 {ns} · 东西 {ew}"


def get_hand_status_string(hand: app.models.Hand) -> str:
    """A one-glyph status for `hand`: complete, abandoned, or still being played."""
    if hand.is_complete:
        return "✔"
    if hand.is_abandoned:
        return "✘"
    return "…"
