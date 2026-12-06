from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import django_tables2 as tables
from django.conf import settings
from django.contrib import messages as django_web_messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.db.models.query import QuerySet
from django.http import (
    HttpRequest,
    HttpResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import escape, format_html
from django.utils.safestring import SafeString
from django.views.decorators.http import require_http_methods
from django_filters import FilterSet
from django_filters.views import FilterView

import app.bidding_notes
import app.dds
import app.kibitz
import app.lifecycle
import app.models
import app.permissions
import app.practice
import app.readers
import app.rendering
import app.visibility
import app.zh
from app import rules
from app.models.common import attribute_names
from app.models.types import PK
from app.rules import Auction
from app.views import Forbid, NotFound
from app.views.misc import (
    AuthedHttpRequest,
    logged_in_as_player_required,
    make_tournament_filter_dropdown_list_items,
)

if TYPE_CHECKING:
    import datetime
    from collections.abc import Iterable

    from app.models.hand import Hand
    from app.readers import AllFourSuitHoldings


logger = logging.getLogger(__name__)


def _localize(stamp: datetime.datetime, zone_name: str | None = None) -> datetime.datetime:
    if zone_name is not None:
        import zoneinfo

        try:
            zone = zoneinfo.ZoneInfo(zone_name)
            return stamp.astimezone(zone)
        except zoneinfo.ZoneInfoNotFoundError:
            pass

    return stamp


def _seat_div_context(
    *,
    hand: app.models.Hand,
    seat: rules.seat.Seat,
    viewer: app.models.Player | None,
    viewer_may_control_this_seat: bool,
) -> dict[str, Any]:
    ds = app.readers.get_display_skeleton(hand=hand, as_dealt=False)
    our_all_four_suit_holding = ds.holdings_by_seat[seat]

    # The skeleton holds every seat's cards, so this is the check that keeps one
    # seat's cards out of another viewer's page. The callers that push this HTML over
    # SSE address it to a single player, but addressing is not a permission check.
    visible = app.visibility.may_see_cards(hand=hand, seat=seat, viewer=viewer)

    if visible:
        card_html_by_direction = app.views.hand._get_card_html(
            all_four=our_all_four_suit_holding,
            hand=hand,
            viewer_may_control_this_seat=viewer_may_control_this_seat,
        )
    else:
        card_html_by_direction = {}

    return {
        "active_seat": hand.active_seat_name,
        "cards": card_html_by_direction,
        "card_backs": range(_card_count(our_all_four_suit_holding)),
        "hidden": not visible,
        "id": seat.name,
    }


def _auction_context_for_hand(hand: app.models.Hand) -> dict[str, Any]:
    # Every path that renders auction.html goes through here, including the two
    # templates that {% include %} it, so this is the one place that has to supply
    # the auction rows.
    return {
        "auction_rows": app.readers.get_auction_display_with_explanations(hand),
        "hand": hand,
        "players_starting_with_west": _players_west_first_context_for_hand(hand),
    }


def _players_west_first_context_for_hand(
    hand: app.models.Hand,
) -> Iterable[tuple[str, dict[str, Any]]]:
    context = {}
    p_b_d_list = list(hand.players_by_direction_letter.items())
    # put West first because "Bridge Writing Style Guide by Richard Pavlicek.pdf" says to
    p_b_d_list.insert(0, p_b_d_list.pop(-1))
    # Hightlight whoever's turn it is
    for direction, player in p_b_d_list:
        this_player_context: dict[str, Any] = {"player": player}
        if player == hand.player_who_may_call:
            this_player_context["class"] = "is-caller"
        else:
            this_player_context["class"] = ""
        context[direction] = this_player_context

    return context.items()


def _bidding_box_context_for_hand(*, hand: Hand, as_viewed_by: app.models.Player) -> dict[str, Any]:
    display_bidding_box = hand.auction.status is rules.auction.Auction.Incomplete

    disabled = True

    if not app.readers.player_has_played_hand(player=as_viewed_by, hand=hand):
        buttons = "No bidding box 'cuz you are not at this table"
    else:
        allowed_caller = hand.auction.allowed_caller()

        if hand.open_access:
            disabled = False
        else:
            if allowed_caller is not None and (as_viewed_by.name == allowed_caller.name):
                disabled = False

        buttons = bidding_box_buttons(
            auction=hand.auction,
            call_post_endpoint=reverse("app:call-post"),
            disabled_because_out_of_turn=disabled,
        )

    return {
        "bidding_box_buttons": buttons,
        "display_bidding_box": display_bidding_box,
        "disabled": disabled,
    }


SUIT_SYMBOL_BY_NAME = {
    "Spades": "♠",
    "Hearts": "♥",
    "Diamonds": "♦",
    "Clubs": "♣",
}

RANK_LABEL_BY_VALUE = {11: "J", 12: "Q", 13: "K", 14: "A"}
# File names in static/app/cards/ use "T" for ten, like most bridge software.
RANK_FILE_LABEL = {10: "T", 11: "J", 12: "Q", 13: "K", 14: "A"}
SUIT_LETTER_BY_NAME = {"Spades": "S", "Hearts": "H", "Diamonds": "D", "Clubs": "C"}


def _rank_label(card: rules.card.Card) -> str:
    return RANK_LABEL_BY_VALUE.get(int(card.rank.value), str(card.rank.value))


def _card_face(card: rules.card.Card) -> str:
    """The card face: one CC0 SVG, stretched to whatever size the card is.

    Every rank is an image now (see docs/README.card-faces.md), so the hand, the
    trick and the review grid all show exactly the same face.
    """
    value = int(card.rank.value)
    label = RANK_FILE_LABEL.get(value, str(value))
    art = static(f"app/cards/{label}{SUIT_LETTER_BY_NAME[card.suit.name()]}.svg")
    return (
        f'<img class="pcard-face" src="{art}" alt="{card.serialize()}" '
        f'draggable="false">'
    )

def _card_count(all_four: AllFourSuitHoldings) -> int:
    """How many cards this seat still holds -- public knowledge, unlike the suits."""
    return sum(len(holding.cards_of_one_suit) for _suit, holding in all_four.items())


def _card_to_html(
    card: rules.card.Card, *, as_button: bool, dim: bool = False
) -> SafeString:
    """One playing card.  A button when the viewer may play it, a span when not."""
    suit = card.suit.name().lower()
    modifier = " pcard--dim" if dim else ""
    if as_button:
        return SafeString(
            f'<button type="button" class="pcard confirm-click{modifier}" data-suit="{suit}" '
            f'name="card" value="{card.serialize()}" '
            f'hx-post="{reverse("app:play-post")}" hx-trigger="confirmed" hx-swap="none" '
            f'data-once hx-sync="this:drop">'
            f"{_card_face(card)}</button>"
        )
    return SafeString(
        f'<span class="pcard is-static{modifier}" data-suit="{suit}">{_card_face(card)}</span>'
    )


def _get_card_html(
    *,
    all_four: AllFourSuitHoldings,
    hand: app.models.Hand,
    viewer_may_control_this_seat: bool,
) -> dict[str, list[SafeString]]:
    suits = {}
    for suit, holding in sorted(all_four.items(), reverse=True):
        active = holding.legal_now and viewer_may_control_this_seat
        # If it's this seat's turn, anything it may not play right now is dimmed, so the
        # legal cards stand out instead of everything looking equally clickable.
        dim = all_four.this_hands_turn_to_play and not holding.legal_now

        suits[suit.name()] = [
            _card_to_html(c, as_button=active, dim=dim)
            for c in sorted(holding.cards_of_one_suit, reverse=True)
        ]

    return suits


def _three_by_three_trick_display_context_for_hand(
    hand: app.models.Hand,
    xscript: rules.xscript.HandTranscript,
) -> dict[str, Any]:
    player_names_by_direction_letter = {
        letter: player.name for letter, player in hand.players_by_direction_letter.items()
    }
    cards_by_direction_letter: dict[str, rules.card.Card] = {}

    lead_came_from: rules.seat.Seat | None = None

    winning_direction = None

    if hand.current_trick:
        tt: app.models.hand.TrickTuple
        for index, tt in enumerate(hand.current_trick):
            if index == 0:
                lead_came_from = tt.seat
            cards_by_direction_letter[tt.seat.value] = tt.card
            if tt.winner:
                winning_direction = tt.seat.value
    elif isinstance(xscript.auction.status, rules.contract.Contract):
        lead_came_from = xscript.next_seat_to_play()

    def c(direction: str) -> str:
        card = cards_by_direction_letter.get(direction)
        css_classes = ["trick-card"]

        if direction == winning_direction:
            css_classes.append("throb-div")

        if card is not None:
            css_classes.append(card.suit.name().lower())
        else:
            # Keep the placeholder text ("__") -- a test looks for it -- but let the
            # stylesheet hide the slot so an unplayed seat reads as empty.
            css_classes.append("is-empty")

        class_attribute = f'class="{" ".join(css_classes)}"'

        player = player_names_by_direction_letter[direction]

        if card is None:
            # "__" stays in the markup because the tests look for it; CSS hides it.
            return (
                f'<span class="trick-name">{player}</span>'
                f'<div {class_attribute} data-card="__" data-seat="{direction}"><span>__</span></div>'
            )

        # Same face as a card in hand, just smaller -- so a played card does not
        # suddenly turn into a different-looking object on the table.
        played_classes = " ".join(["pcard", *css_classes])
        return (
            f'<span class="trick-name">{player}</span>'
            f'<div class="{played_classes}" '
            f'data-card="{card.serialize()}" data-seat="{direction}">{_card_face(card)}</div>'
        )

    arrow = ""
    if lead_came_from is not None:
        glyph = {"N": "↑", "E": "→", "S": "↓", "W": "←"}[lead_came_from.value]
        arrow = f'<span class="trick-arrow" data-lead="{lead_came_from.value}">{glyph}</span>'

    return {
        "three_by_three_trick_display": {
            "rows": [
                ["", c(rules.seat.Seat.NORTH.value), ""],
                [
                    c(rules.seat.Seat.WEST.value),
                    arrow,
                    c(rules.seat.Seat.EAST.value),
                ],
                ["", c(rules.seat.Seat.SOUTH.value), ""],
            ],
        },
    }


def _bidding_box_HTML_for_hand_for_player(hand: app.models.Hand, player: app.models.Player) -> str:
    context = _bidding_box_context_for_hand(hand=hand, as_viewed_by=player)
    return render_to_string("bidding-box.html", context)


def _three_by_three_HTML_for_trick(hand: app.models.Hand) -> str:
    xscript = hand.get_xscript()
    context = _three_by_three_trick_display_context_for_hand(hand, xscript)
    return render_to_string("3x3-trick-display.html", context)


def _hand_context_for_player(
    *,
    hand: app.models.Hand,
    seat: rules.seat.Seat,
    viewer: app.models.Player | None,
    viewer_may_control_this_seat: bool,
) -> dict[str, Any]:
    context = _seat_div_context(
        hand=hand,
        seat=seat,
        viewer=viewer,
        viewer_may_control_this_seat=viewer_may_control_this_seat,
    )
    return context | {"class": ""}


def _hand_HTML_for_seat(
    *,
    hand: app.models.Hand,
    seat: rules.seat.Seat,
    viewer: app.models.Player | None,
    viewer_may_control_this_seat: bool,
) -> str:
    """One seat's cards, as `viewer` may see them. The SSE push path renders this."""
    context = _hand_context_for_player(
        hand=hand,
        seat=seat,
        viewer=viewer,
        viewer_may_control_this_seat=viewer_may_control_this_seat,
    )

    return render_to_string(
        "hand-div.html",
        context,
    )


def auction_history_HTML_for_table(
    *, hand: app.models.Hand, as_viewed_by: app.models.Player | None = None
) -> str:
    context = _auction_context_for_hand(hand) | {"user": as_viewed_by}
    return render_to_string("auction.html", context)


def _four_hands_context_for_hand(
    *,
    as_viewed_by: app.models.Player | None = None,
    hand: app.models.Hand,
    xscript: rules.xscript.HandTranscript | None = None,
    as_dealt: bool = False,
) -> dict[str, Any]:
    skel = app.readers.get_display_skeleton(hand=hand, as_dealt=as_dealt)

    cards_by_direction_display = {}
    libSeat: rules.seat.Seat

    viewers_seat: rules.seat.Seat | None = None
    for libSeat, suitholdings in skel.items():
        this_seats_player = hand.modPlayer_by_seat(libSeat)

        visible = app.visibility.may_see_cards(
            hand=hand, seat=libSeat, viewer=as_viewed_by, as_dealt=as_dealt
        )

        if visible:
            card_html_by_suit = _get_card_html(
                all_four=suitholdings,
                hand=hand,
                viewer_may_control_this_seat=app.visibility.may_control_seat(
                    hand=hand, seat=libSeat, viewer=as_viewed_by
                ),
            )
        else:
            card_html_by_suit = {}

        cards_by_direction_display[libSeat.name] = {
            "cards": card_html_by_suit,
            "card_backs": range(_card_count(suitholdings)),
            "hidden": not visible,
            "player": this_seats_player,
        }

        if as_viewed_by is not None and this_seats_player.pk == as_viewed_by.pk:
            cards_by_direction_display["current_player"] = cards_by_direction_display[libSeat.name]
            assert viewers_seat is None
            viewers_seat = libSeat

    xscript = hand.get_xscript()

    always = _auction_context_for_hand(hand) | {
        "annotated_tricks": app.readers.get_annotated_tricks(hand),
        "card_display": cards_by_direction_display,
        "dummy_player": (
            hand.get_xscript().auction.dummy if hand.get_xscript().auction.found_contract else None
        ),
        "tournament_status": f"{hand.board.tournament} {hand.board.tournament.is_complete=}",
        "viewers_seat": viewers_seat,
    }

    as_viewed_by_is_dummy = False
    if hand.get_xscript().auction.found_contract and as_viewed_by is not None:
        assert hand.dummy is not None
        as_viewed_by_is_dummy = (
            hand.players_by_direction_letter[hand.dummy.seat.value] == as_viewed_by
        )

    # The extra "here is dummy, you play it" panel is for the declarer only.  Dummy
    # itself is face-up on the table for everybody, so defenders and spectators get
    # it there; duplicating it into their own hand area made it look like they were
    # expected to play those cards.
    declarer = hand.model_declarer
    viewer_is_declarer = (
        as_viewed_by is not None
        and declarer is not None
        and declarer.pk == as_viewed_by.pk
    )
    if (
        xscript.auction.found_contract
        and not as_viewed_by_is_dummy
        and viewer_is_declarer
    ):
        cards_by_direction_display["dummy_hand"] = cards_by_direction_display[
            xscript.auction.dummy.seat.name
        ]

    if not hand.is_complete:
        return always | _three_by_three_trick_display_context_for_hand(hand, xscript=xscript)

    return always


def bidding_box_buttons(
    *,
    auction: rules.auction.Auction,
    call_post_endpoint: str,
    disabled_because_out_of_turn=False,
) -> SafeString:
    assert isinstance(auction, rules.auction.Auction)

    legal_calls = auction.legal_calls()

    def denomination_class(call: rules.contract.Call) -> str:
        """红/黑/无将，要让叫牌盘一眼分得出花色。"""
        denomination = getattr(call, "denomination", None)
        if denomination is None:
            # Pass/Double/Redouble have no denomination; 1N..7N are Bids without one.
            return "nt" if isinstance(call, rules.contract.Bid) else "call"
        if denomination.name() in {"Hearts", "Diamonds"}:
            return "red"
        return "black"

    def bid_face(call: rules.contract.Call) -> str:
        """叫品画成一张小牌：点数在上、花色在下；特殊叫品仍用文字。"""
        if isinstance(call, rules.contract.Bid):
            symbol = SUIT_SYMBOL_BY_NAME.get(call.denomination.name(), "") if call.denomination else "NT"
            return (
                f'<span class="bid-rank">{call.level}</span>'
                f'<span class="bid-suit">{symbol}</span>'
            )
        return app.zh.call_text(call.str_for_bidding_box())

    def buttonize(*, call: rules.contract.Call, active=True):
        class_ = f"bid-btn bid-btn--{denomination_class(call)}"
        text = bid_face(call)

        if disabled_because_out_of_turn:
            text = text if active else f"<s>{text}</s>"
            active = False
            class_ += " bid-btn--disabled"

        # All one line for ease of unit testing
        confirm_class = " confirm-click" if active else ""
        hx_trigger = """hx-trigger="confirmed" """ if active else ""
        note = app.bidding_notes.explain(call)
        title = f' title="{escape(note)}"' if note else ""
        return (
            """<button type="button" """
            + """hx-include="this" """
            + f"""hx-post="{call_post_endpoint}" """
            + hx_trigger
            + """hx-swap="none" """
            + """data-once hx-sync="this:drop" """
            + f"""name="call" value="{call.serialize()}" """
            + f"""class="{class_}{confirm_class}"{title} {"" if active else "disabled"}>"""
            + text
            + """</button>\n"""
        )

    rows = []
    bids_by_level = [
        [
            rules.contract.Bid(level=level, denomination=denomination)
            for denomination in [*list(rules.card.Suit), None]
        ]
        for level in range(1, 8)
    ]

    for bids in bids_by_level:
        row = '<div class="bid-row">'

        buttons = []
        for b in bids:
            active = b in legal_calls
            buttons.append(buttonize(call=b, active=active))

        row += "".join(buttons)

        row += "</div>"

        rows.append(row)

    top_button_group = """<div class="bid-row bid-row--calls">"""
    for call in (
        rules.contract.Pass,
        rules.contract.Double,
        rules.contract.Redouble,
    ):
        active = call in legal_calls

        top_button_group += buttonize(call=call, active=active)

    top_button_group += "</div>"

    joined_rows = "\n".join(rows)
    return SafeString(f"""{top_button_group}{joined_rows}""")


def _kick_bots(hand: app.models.Hand) -> None:
    """Let computer seats answer right away after a human action.

    A claim that ends the hand deals the next board, so in that case the seats that
    need to move belong to whichever hand the tournament is playing now.
    """
    try:
        app.practice.advance_bots_for_tournament(hand.board.tournament)
    except Exception:  # pragma: no cover - never break the human's turn over a bot bug
        logger.exception("Bots failed to follow up on %s", hand)


@require_http_methods(["POST"])
@logged_in_as_player_required()
def hand_claim_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """庄家声称：剩下的牌里我能拿 N 墩，等防守方确认。"""
    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    player = request.user.player
    assert player is not None

    try:
        tricks = int(str(request.POST.get("tricks", "")).strip())
    except ValueError:
        django_web_messages.error(request, "墩数得是整数。")
        return redirect("app:hand-dispatch", pk=hand.pk)

    try:
        hand.claim(player=player, tricks=tricks)
    except app.models.HandError as e:
        django_web_messages.error(request, str(e))
        return redirect("app:hand-dispatch", pk=hand.pk)

    django_web_messages.info(request, f"你声称能拿 {tricks} 墩，等防守方确认。")
    _kick_bots(hand)
    return redirect("app:hand-dispatch", pk=hand.pk)


@require_http_methods(["POST"])
@logged_in_as_player_required()
def hand_claim_respond_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """防守方确认或拒绝庄家的声称。"""
    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    player = request.user.player
    assert player is not None

    action = request.POST.get("action")
    try:
        if action == "accept":
            hand.accept_claim(player=player)
            django_web_messages.success(
                request, f"你确认了声称：{hand.claimed_tricks} 墩，这一副结束。"
            )
        elif action == "reject":
            hand.reject_claim(player=player)
            django_web_messages.info(request, "你拒绝了声称，继续打。")
        else:
            django_web_messages.error(request, "不认识这个操作。")
    except app.models.HandError as e:
        django_web_messages.error(request, str(e))

    _kick_bots(hand)
    return redirect("app:hand-dispatch", pk=hand.pk)


def hand_dispatch_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """Serve one of a hand's two pages, or a 403 saying why not.

    `app.visibility.hand_access` makes the decision; this only turns it into a
    response.
    """
    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    viewer = _player_of(request)

    if viewer is not None and viewer.is_director:
        app.models.record_director_action(
            actor=viewer,
            kind=app.models.DirectorAction.KIND_VIEW_HAND,
            tournament=hand.board.tournament,
            hand=hand,
            detail=f"查看第 {hand.board.display_number} 副（桌 {hand.table_display_number}）",
            dedupe_seconds=300,
        )

    # Administrators can watch any hand, live, with every card face up.  They are
    # spectators: this is the read-only view, so there is nothing to act on.
    if getattr(request.user, "is_staff", False):
        return _everything_read_only_view(request, hand)

    access = app.visibility.hand_access(hand=hand, viewer=viewer)

    if access.mode is app.visibility.HandViewMode.forbidden:
        return Custom403(request, access.explanation)

    app.kibitz.apply(hand=hand, viewer=viewer)

    if access.mode is app.visibility.HandViewMode.interactive:
        return _interactive_view(request, hand)

    return _everything_read_only_view(request, hand)


def _player_of(request: HttpRequest) -> app.models.Player | None:
    """The Player behind this request, or None for anonymous and for the admin account."""
    return getattr(request.user, "player", None)


@require_http_methods(["POST"])
@login_required
def hand_leave_view(request: HttpRequest, pk: PK) -> HttpResponse:
    """离开牌桌。

    练习桌：只是结束这一局练习。
    私人房间：整个房间结束并删除。
    正式比赛：比赛到此结束，按已经打完的牌结算，比赛记录保留。
    """
    player = _player_of(request)
    if player is None:
        return redirect("app:home")

    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    if player.current_hand != hand:
        django_web_messages.info(request, "你已经不在这局里了。")
        return redirect("app:home")

    is_practice = hand.board.group == app.models.common.PRACTICE_BOARD_GROUP
    tournament = hand.board.tournament

    if is_practice:
        player.abandon_my_hand(reason="练习结束", advance_round=False)
        django_web_messages.success(request, "已经离开练习桌。想再打一副，点「练习桌」。")
        return redirect("app:home")

    if tournament.is_private:
        app.lifecycle.delete_room(tournament)
        django_web_messages.warning(request, "你离开了牌桌，这个房间已经结束并删除。")
        return redirect("app:home")

    app.lifecycle.finish_tournament(
        tournament, reason=f"{player.name} 离开比赛，比赛结束"
    )
    django_web_messages.warning(request, "你离开了比赛，这场比赛已结束并按已打的牌结算。")
    return redirect("app:tournament", pk=tournament.pk)


def _leave_label_for(hand: app.models.Hand) -> str:
    if hand.board.group == app.models.common.PRACTICE_BOARD_GROUP:
        return "结束练习"
    if hand.board.tournament.is_private:
        return "离开牌桌"
    return "离开比赛"


def _leave_confirm_for(hand: app.models.Hand) -> str:
    """What the 「离开牌桌」 button is about to cost, in one sentence."""
    if hand.board.group == app.models.common.PRACTICE_BOARD_GROUP:
        return "结束这一局练习吗？"
    if hand.board.tournament.is_private:
        return "离开牌桌会结束并删除这个房间，另外三个人也会一起被请离。确定吗？"
    return "离开比赛会结束这场比赛并按已打的牌结算，其他桌也会一起结束。确定吗？"


@require_http_methods(["POST"])
@logged_in_as_player_required()
def hand_swap_seats_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """和搭档对调座位，就在这一副开牌之前。

    整对换边（我们打东西、他们打南北）牵涉到对手，只有裁判能定，见
    `hand_seats_view`。
    """
    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    player = request.user.player
    assert player is not None

    try:
        new_seat = hand.swap_with_partner(player)
    except app.models.HandError as e:
        django_web_messages.error(request, str(e))
    else:
        partner_seat = app.models.Hand.PARTNER_SEAT_NAME[new_seat]
        django_web_messages.success(
            request,
            f"换好了：你现在坐{SEAT_LABELS[new_seat]}家，搭档坐{SEAT_LABELS[partner_seat]}家。",
        )

    return redirect("app:hand-dispatch", pk=hand.pk)


@require_http_methods(["POST"])
@login_required
def hand_seats_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """裁判改座位，或者让电脑替某一个座位把这一副打完。

    两种 POST：

    * `action=bot`、`seat=North`、`playing=1|0` —— 这个座位由电脑代打 / 还给本人；
    * 否则按 `seat_North`、`seat_East`… 里选的选手重排座位（只能在桌上这四个人之间
      换，而且不能把搭档拆开，见 `Hand.reseat`）。
    """
    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    director = _player_of(request)
    if not app.permissions.is_director(director):
        return Forbid("只有裁判能调整座位。")

    tournament = hand.board.tournament
    action = request.POST.get("action", "reseat")

    try:
        if action == "bot":
            seat = (request.POST.get("seat") or "").strip()
            playing = request.POST.get("playing") == "1"
            player = hand.set_bot_playing(seat=seat, playing=playing)
            detail = (
                f"{SEAT_LABELS.get(seat, seat)} {player.name}："
                + ("电脑代打" if playing else "还给本人")
            )
            kind = app.models.DirectorAction.KIND_BOT_SEAT
            message = (
                f"{SEAT_LABELS.get(seat, seat)}位改成电脑代打。"
                if playing
                else f"{SEAT_LABELS.get(seat, seat)}位还给 {player.name} 本人。"
            )
        else:
            seated = {p.pk: p for p in hand.players()}
            arrangement: dict[str, app.models.Player] = {}
            for name in attribute_names:
                raw = (request.POST.get(f"seat_{name}") or "").strip()
                if not raw.isdigit() or int(raw) not in seated:
                    raise app.models.HandError("四个座位都得从这桌上的人里选。")
                arrangement[name] = seated[int(raw)]

            hand.reseat(arrangement)
            detail = "、".join(f"{SEAT_LABELS[n]}={arrangement[n].name}" for n in attribute_names)
            kind = app.models.DirectorAction.KIND_RESEAT
            message = "座位已调整：" + detail
    except app.models.HandError as e:
        django_web_messages.error(request, str(e))
        return redirect("app:hand-dispatch", pk=hand.pk)

    app.models.record_director_action(
        actor=director,
        kind=kind,
        tournament=tournament,
        hand=hand,
        detail=detail[:200],
    )
    django_web_messages.success(request, message)
    # 换完座位、或者刚把某个座位交给电脑，可能立刻就该谁动 —— 别等下一秒的时钟。
    _kick_bots(hand)
    return redirect("app:hand-dispatch", pk=hand.pk)


def _next_hand_url(hand: app.models.Hand, viewer: app.models.Player | None) -> str | None:
    """Where to go after this finished board: the next one the viewer is in.

    Finishing a board deals the next one at the table; the finished hand's own page
    would otherwise leave the player sitting on the result screen.
    """
    if viewer is None or not (hand.is_complete or hand.is_abandoned):
        return None
    nxt = viewer.current_hand
    if nxt is None or nxt.pk == hand.pk:
        return None
    if nxt.board.tournament_id != hand.board.tournament_id or nxt.is_complete:
        return None
    return reverse("app:hand-dispatch", kwargs={"pk": nxt.pk})


def _read_only_context(request: AuthedHttpRequest, hand: app.models.Hand) -> dict[str, Any]:
    xscript = hand.get_xscript()
    a = xscript.auction
    c = a.status

    context = _four_hands_context_for_hand(as_viewed_by=None, hand=hand, as_dealt=True)
    # The reveal table draws the trick in the middle, so it needs the same 3x3 rows the
    # interactive page has.  `as_dealt=True` above means the cards are not truncated by
    # the kibitz delay, but the *plays* are: this context comes from `xscript`, which is
    # already cut to the spectator's cutoff.
    context |= _three_by_three_trick_display_context_for_hand(hand, xscript=xscript)

    # 打完的牌才做双明手复盘：正在打的牌算出来会泄露“还能拿几墩”。
    # 键总是存在（django-fastdev 会对缺键报错）。
    context["dd_table"] = app.dds.analyse_board(hand.board) if hand.is_complete else None
    context["scoreboard"] = (
        hand.board.tournament.final_scoreboard()
        if hand.is_complete and hand.board.tournament.is_complete
        else None
    )

    # Keys the shared header/banner templates read, needed on both branches.
    context |= {
        "active_seat": hand.active_seat_name,
        "history": _players_west_first_context_for_hand(hand),
        "terse_description": _terse_description(hand),
        "interaction_hint": app.readers.get_interaction_hint(hand=hand, viewer=None),
        "next_hand_url": _next_hand_url(hand, getattr(request.user, "player", None)),
    }

    if c is Auction.PassedOut:
        context |= {
            "score": 0,
            "vars_score": {"passed_out": 0},
        }
    else:
        broken_down_score = hand.final_score()

        if broken_down_score == 0:
            score_description = "四家不叫"
        elif broken_down_score is None:
            score_description = "仍在进行中"
        else:
            score_description = f"{app.zh.trick_summary_text(broken_down_score.trick_summary)}："

            if broken_down_score.total < 0:  # defenders got points
                score_description += f"防守方得 {-broken_down_score.total} 分"
            else:
                score_description += f"庄家方得 {broken_down_score.total} 分"

        context |= {
            "score": score_description,
        }

    context |= _hand_result_context(hand=hand, viewer=_player_of(request))

    # The table layout in reveal-table.html is shared with the interactive page, so it
    # needs the same seat geometry.  With no viewer, South is at the bottom.
    viewer = _player_of(request)
    context["seat_positions"] = seat_positions_for(None)
    context["can_direct"] = bool(getattr(getattr(request, "user", None), "is_staff", False)) or (
        viewer is not None and viewer.is_director
    )
    # 管理员和裁判是两件事：staff 能看四家牌，但暂停/改分/改座位只有裁判能做。
    context["viewer_is_director"] = viewer is not None and viewer.is_director
    context["viewer_is_admin"] = bool(getattr(getattr(request, "user", None), "is_staff", False))
    # 改座位是真有副作用的操作，只给裁判本人（staff 只是能看牌）。
    context |= _seat_panel_context(
        hand=hand, may_seat=viewer is not None and viewer.is_director
    )

    return context


def _everything_read_only_view(request: AuthedHttpRequest, hand: app.models.Hand) -> HttpResponse:
    return TemplateResponse(
        request,
        "read-only_hand.html",
        context=_read_only_context(request, hand),
    )


@require_http_methods(["GET"])
def hand_live_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """只读页里"会变的那一块"，给 SSE 事件用的。

    裁判/观众看的页面没有选手那种逐块推送，所以收到这一桌的 `table` 事件时，用 htmx
    把整块内容重新取一遍——叫牌、这一墩、四家手牌、比分全在这一块里，一次换完，不
    用刷新页面。观战延迟仍然生效（`app.kibitz.apply` 会按观众身份截断牌谱）。
    """
    hand: app.models.Hand = app.models.Hand.objects.get_or_404(pk=pk)
    viewer = _player_of(request)

    if not getattr(request.user, "is_staff", False):
        access = app.visibility.hand_access(hand=hand, viewer=viewer)
        if access.mode is app.visibility.HandViewMode.forbidden:
            return Forbid(access.explanation)

    app.kibitz.apply(hand=hand, viewer=viewer)
    return TemplateResponse(
        request,
        "read-only-body.html",
        context=_read_only_context(request, hand),
    )


SEAT_LABELS = {"North": "北", "East": "东", "South": "南", "West": "西"}


def _seat_panel_context(*, hand: app.models.Hand, may_seat: bool) -> dict[str, Any]:
    """The director's "改座位 / 电脑代打" panel.

    django-fastdev blows up on a missing template variable, so every key is here even
    when the panel is hidden.
    """
    rows = [
        {
            "seat": name,
            "label": SEAT_LABELS[name],
            "player": getattr(hand, name),
            "bot_playing": bool(getattr(hand, name).effective_allow_bot_to_play_for_me),
        }
        for name in attribute_names
    ]
    return {
        "seat_panel": {
            "visible": may_seat and not (hand.is_complete or hand.is_abandoned),
            "rows": rows,
            "players": [row["player"] for row in rows],
        }
    }


def _hand_result_context(
    *, hand: app.models.Hand, viewer: app.models.Player | None
) -> dict[str, Any]:
    """A prominent "you made / went down" panel, and where this board ranked.

    The header already carried the score, but in a small grey pill that is easy to
    miss. A finished hand now says what happened in a sentence, who got the points,
    and -- for a tournament -- how this result compared with the other tables that
    played the same board.
    """
    context: dict[str, Any] = {
        "result_headline": "",
        "result_points": "",
        "result_side": "",
        "result_side_label": "",
        "result_points_abs": 0,
        "result_contract_text": "",
        "result_declarer": "",
        "result_tricks": 0,
        "result_viewer_won": False,
        "result_viewer_lost": False,
        "board_rank": None,
        "board_ranked_hands": 0,
        "is_practice": hand.board.group == app.models.common.PRACTICE_BOARD_GROUP,
    }

    if not hand.is_complete or hand.is_abandoned:
        return context

    score = hand.final_score()
    if score is None or score == 0:
        context["result_headline"] = "四家不叫，没有人得分"
        return context

    context["result_headline"] = app.zh.trick_summary_text(score.trick_summary)
    if score.total < 0:
        context["result_points"] = f"防守方 +{-score.total}"
        context["result_side"] = "EW"
    else:
        context["result_points"] = f"庄家方 +{score.total}"
        context["result_side"] = "NS"

    context["result_side_label"] = "南北" if context["result_side"] == "NS" else "东西"
    context["result_points_abs"] = abs(score.total)

    contract = hand.get_xscript().auction.status
    if getattr(contract, "declarer", None) is not None:
        context["result_contract_text"] = app.zh.contract_text(contract)
        context["result_declarer"] = contract.declarer.name
        tricks = (
            score.north_south_tricks
            if context["result_side"] == "NS"
            else score.east_west_tricks
        )
        context["result_tricks"] = tricks

    if viewer is not None:
        viewer_side = next(
            (
                "NS" if seat in ("North", "South") else "EW"
                for seat in app.models.common.attribute_names
                if getattr(hand, seat).pk == viewer.pk
            ),
            None,
        )
        if viewer_side is not None:
            context["result_viewer_won"] = viewer_side == context["result_side"]
            context["result_viewer_lost"] = viewer_side != context["result_side"]

    if hand.board.group != app.models.common.PRACTICE_BOARD_GROUP:
        rank, count = _board_rank(hand)
        context["board_rank"] = rank
        context["board_ranked_hands"] = count

    return context


def _board_rank(hand: app.models.Hand) -> tuple[int | None, int]:
    """Where this hand's N/S result sits among the other tables on the same board.

    "1" means the best North/South score. Practice boards are excluded by the caller.
    """
    scored: list[tuple[int, app.models.Hand]] = []
    for other in app.models.Hand.objects.filter(
        board=hand.board, is_complete=True, abandoned_because__isnull=True
    ).select_related("board"):
        other_score = other.final_score()
        if other_score is None or other_score == 0:
            continue
        scored.append((other_score.north_south_points - other_score.east_west_points, other))

    if len(scored) < 2:
        return None, len(scored)

    mine = next(
        (index for index, (_, other) in enumerate(scored) if other.pk == hand.pk), None
    )
    if mine is None:
        return None, len(scored)

    my_score = scored[mine][0]
    rank = 1 + sum(1 for value, _ in scored if value > my_score)
    return rank, len(scored)


_CLOCKWISE_SEATS = ["N", "E", "S", "W"]
_SEAT_LETTER_BY_NAME = {"North": "N", "East": "E", "South": "S", "West": "W"}
_DISPLAY_POSITION_BY_OFFSET = {0: "south", 1: "west", 2: "north", 3: "east"}


def seat_positions_for(viewer_seat_name: str | None) -> dict[str, str]:
    """Actual seat name -> where it is drawn on screen.

    The table is shown first-person: your seat at the bottom, partner at the top.
    A spectator (no seat) gets the conventional North-at-the-top layout.
    """
    if viewer_seat_name is None:
        return {"North": "north", "East": "east", "South": "south", "West": "west"}

    viewer = _SEAT_LETTER_BY_NAME[viewer_seat_name]
    base = _CLOCKWISE_SEATS.index(viewer)
    return {
        name: _DISPLAY_POSITION_BY_OFFSET[
            (_CLOCKWISE_SEATS.index(letter) - base) % 4
        ]
        for name, letter in _SEAT_LETTER_BY_NAME.items()
    }

def _interactive_view(request: AuthedHttpRequest, hand: app.models.Hand) -> HttpResponse:
    as_viewed_by = request.user.player

    context = (
        _four_hands_context_for_hand(as_viewed_by=as_viewed_by, hand=hand)
        | {
            "active_seat": hand.active_seat_name,
            "terse_description": _terse_description(hand),
            "trick_counts_string": app.readers.get_trick_counts_string(hand),
            "interaction_hint": app.readers.get_interaction_hint(hand=hand, viewer=as_viewed_by),
            "is_practice": hand.board.group == app.models.common.PRACTICE_BOARD_GROUP,
            "leave_confirm": _leave_confirm_for(hand),
            "leave_label": _leave_label_for(hand),
            "next_hand_url": _next_hand_url(hand, as_viewed_by),
        }
        | _auction_context_for_hand(hand)
        | _claim_context_for_hand(hand=hand, viewer=as_viewed_by)
    )

    if as_viewed_by is not None:
        context |= _bidding_box_context_for_hand(as_viewed_by=as_viewed_by, hand=hand)

    viewers_seat = context.get("viewers_seat")
    context["seat_positions"] = seat_positions_for(
        getattr(viewers_seat, "name", None)
    )

    # 「和搭档对调座位」：开牌之前才有意义，开了牌庄家和明手就定了，再换谁都糊涂。
    context["can_swap_seats"] = False
    context["swap_seat_label"] = ""
    if as_viewed_by is not None and not (hand.is_complete or hand.is_abandoned):
        viewers_seat_name = hand.seat_name_of(as_viewed_by)
        if viewers_seat_name is not None and hand.get_xscript().num_plays == 0:
            context["can_swap_seats"] = True
            context["swap_seat_label"] = SEAT_LABELS[
                app.models.Hand.PARTNER_SEAT_NAME[viewers_seat_name]
            ]

    return TemplateResponse(request, "interactive_hand.html", context=context)


def _claim_context_for_hand(
    *, hand: app.models.Hand, viewer: app.models.Player | None
) -> dict[str, Any]:
    """What the claim panel needs: whether you may claim, or must answer one."""
    # `django-fastdev` raises on missing template variables, so hand back every key
    # even when claim isn't on the table. The template keys off them either way.
    context = {
        "can_claim": False,
        "can_respond_to_claim": False,
        "pending_claim_tricks": None,
        "claim_by_name": "",
        "remaining_tricks": 0,
    }

    if viewer is None or hand.is_complete or hand.is_abandoned:
        return context
    if hand.declarer is None or hand.model_declarer is None:
        # 还没叫出定约，没有庄家，也就没有声称。
        return context

    is_declarer = viewer.pk == hand.model_declarer.pk
    is_defender = viewer.pk in hand._defender_pks()

    try:
        remaining_tricks = max(0, (52 - hand.get_xscript().num_plays) // 4)
    except Exception:
        remaining_tricks = 0

    return {
        "can_claim": is_declarer and not hand.has_pending_claim,
        "can_respond_to_claim": is_defender and hand.has_pending_claim,
        "pending_claim_tricks": hand.claimed_tricks if hand.has_pending_claim else None,
        "claim_by_name": (
            hand.claim_by.name if hand.claim_by_id and hand.has_pending_claim else ""
        ),
        "remaining_tricks": remaining_tricks,
    }


def _terse_description(hand: Hand) -> str:
    return format_html(
        '<a href="{}">{}</a>',
        reverse("app:board-archive", kwargs=dict(pk=hand.board.pk)),
        hand,
    )


def Custom403(request: HttpRequest, content: str) -> HttpResponse:
    rv = render(request, "custom403.html", context=dict(content=content))
    rv.status_code = 403
    return rv


def hand_serialized_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    preferred_type = request.get_preferred_type(["text/html", "application/json"])  # type: ignore [attr-defined]

    hand = app.models.Hand.objects.get_or_404(pk=pk)
    viewer = _player_of(request)

    # The same gate as the HTML pages: whoever may not load the page may not have the
    # transcript either. Which of the two pages they'd have got doesn't matter here.
    access = app.visibility.hand_access(hand=hand, viewer=viewer)
    if access.mode is app.visibility.HandViewMode.forbidden:
        return Custom403(request, access.explanation)

    app.kibitz.apply(hand=hand, viewer=viewer)

    if viewer is None:
        # Anonymous visitors only get this far for an event that is already over; so
        # do staff accounts, which have no Player of their own.
        xscript = hand.get_xscript()
    else:
        match app.visibility.card_visibility_level(board=hand.board, viewer=viewer):
            case app.visibility.CardVisibility.dummys_hand | app.visibility.CardVisibility.own_hand:
                # Those two levels mean the player sat at *some* hand for this board.
                # If it wasn't this one, they get nothing; the dispatcher above
                # already turns that case away, but this does not depend on it.
                seat = app.visibility.seat_of_viewer_at_hand(hand=hand, viewer=viewer)
                if seat is None:
                    return Forbid("你没打过这局，所以看不到。")
                xscript = hand.get_xscript().as_viewed_by(seat)
            case app.visibility.CardVisibility.everything:
                xscript = hand.get_xscript()
            case _:
                return Forbid("你没有权限查看这局。")

    context = {
        "board": hand.board.display_number,
        "table": hand.table_display_number,
        "tempo_seconds": hand.board.tournament.tempo_seconds,
        "tournament": hand.board.tournament.display_number,
        "xscript": xscript.serializable(),
    }

    if preferred_type == "application/json":
        return HttpResponse(
            json.dumps(context),
            headers={"Content-Type": "application/json"},
        )
    return TemplateResponse(request, "serialized-hand.html", context=context)


class HandFilter(FilterSet):
    class Meta:
        model = app.models.Hand
        fields = ["board__tournament__display_number"]


class HandTable(tables.Table):
    board = tables.Column(verbose_name="牌副")
    players = tables.Column(orderable=False, verbose_name="牌手")
    result = tables.Column(orderable=False, empty_values=(), verbose_name="结果")
    status = tables.Column(orderable=False, empty_values=(), verbose_name="状态")
    table = tables.Column(accessor=tables.A("table_display_number"), verbose_name="牌桌")
    tournament_number = tables.Column(
        accessor=tables.A("board__tournament__display_number"), verbose_name="比赛"
    )

    def render_board(self, value) -> SafeString:
        return format_html(
            """<a href="{}">{}</a>""",
            reverse("app:board-archive", kwargs=dict(pk=value.pk)),
            value.display_number,
        )

    def render_players(self, value) -> SafeString:
        return SafeString(", ".join([app.rendering.player_link(p) for p in value]))

    # A column cannot reach a reader through an accessor, so this renders the status
    # itself, the way render_result does.
    def render_status(self, record) -> SafeString:
        glyph = app.readers.get_hand_status_string(record)
        label = {"✔": "已完成", "✘": "已作废", "…": "进行中"}.get(glyph, glyph)
        return format_html('<span class="status-pill">{}</span>', label)

    def render_result(self, record) -> SafeString:
        summary_for_this_viewer, _ = app.readers.get_hand_summary(
            hand=record, as_viewed_by=getattr(self.request.user, "player", None)
        )
        return format_html(
            """<a href="{}">{}</a>""",
            reverse("app:hand-dispatch", kwargs=dict(pk=record.pk)),
            summary_for_this_viewer,
        )


class HandListView(tables.SingleTableMixin, FilterView):
    model = app.models.Hand
    table_class = HandTable
    template_name = "hand_list.html"

    filterset_class = HandFilter

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        # Work out the active chip here rather than in the template: a missing query
        # parameter is truthy inside fastdev's `{% if %}`, so `{% if not request.GET.x %}`
        # does not mean "not set".
        state = self.request.GET.get("state")
        return super().get_context_data(**kwargs) | {
            "dropdown_list_items": make_tournament_filter_dropdown_list_items(
                self.request, "board__tournament__display_number"
            ),
            "state_filter": state if state in {"live", "done"} else "all",
        }

    def get_queryset(self) -> QuerySet:
        amended_attr_names = [f"{a}__user" for a in attribute_names]
        played_by = self.request.GET.get("played_by")
        assert self.model is not None
        qs = self.model.objects.select_related(
            "board", "board__tournament", *attribute_names, *amended_attr_names
        ).order_by("-board_id")
        if played_by is not None and played_by.isdigit():
            qs = qs.filter(app.models.Hand.has_player(int(played_by)))

        # The list holds hands in every state, so let the viewer narrow it without
        # pretending "记录" means "finished".
        match self.request.GET.get("state"):
            case "live":
                qs = qs.filter(is_complete=False, abandoned_because__isnull=True)
            case "done":
                qs = qs.filter(Q(is_complete=True) | Q(abandoned_because__isnull=False))

        return qs


class HandsByTableAndBoardGroupView(HandListView):
    def get_queryset(self) -> QuerySet:
        board_group = self.kwargs.get("board_group")
        table_display_number = self.kwargs.get("table_display_number")
        tournament_pk = self.kwargs.get("tournament_pk")

        qs = super().get_queryset()

        return qs.filter(
            board__group=board_group,
            table_display_number=table_display_number,
            board__tournament=tournament_pk,
        )


@logged_in_as_player_required(redirect=False)
def hand_xscript_updates_view(request, pk: PK, calls: int, plays: PK) -> HttpResponse:
    hand: app.models.Hand = get_object_or_404(app.models.Hand, pk=pk)

    player = request.user.player
    assert player is not None

    if player not in hand.players_by_direction_letter.values():
        return Forbid("你不在这一桌。")

    whats_new = app.readers.get_xscript_updates(hand=hand, num_calls=calls, num_plays=plays)
    return HttpResponse(json.dumps(whats_new), headers={"Content-Type": "text/json"})


@require_http_methods(["POST"])
@logged_in_as_player_required()
def open_access_toggle_view(request: AuthedHttpRequest, hand_pk: PK) -> HttpResponse:
    if settings.DEPLOYMENT_ENVIRONMENT == "production":
        return NotFound("没找到你要的内容。")

    viewer = request.user.player
    assert viewer is not None
    if not app.permissions.is_director(viewer):
        return Forbid("只有裁判能切换“明牌”调试开关。")

    hand: app.models.Hand = get_object_or_404(app.models.Hand, pk=hand_pk)

    hand.toggle_open_access()
    return HttpResponse(f"{hand=} {hand.open_access=}")
