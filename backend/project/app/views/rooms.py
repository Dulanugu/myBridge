"""私人房间：四个座位坐满就开赛，不用等报名截止。

房间就是一个 `is_private=True` 的 `Tournament`，靠邀请码找到。它和公开比赛
共用同一套发牌、叫牌、打牌、计分逻辑；区别只在入口和开赛方式：

* 不出现在大厅的公开比赛列表里，也不会被“新建比赛”捡走；
* 报名截止时间设在一年后，所以时钟不会替它开赛（也就不会塞满机器人）；
* 房间有四个座位（北/东/南/西），人一个一个坐进来，坐满四个就能开赛。

北+南是一对，东+西是一对。没人会替你配电脑搭档：你坐下之后，位置空着就空着，
等同事进来自己挑一个空位。开赛前所有人都可以换到任意空位。
"""

from __future__ import annotations

import hashlib
import logging

from django.contrib import messages as django_web_messages
from django.db import transaction
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

import app.lifecycle
import app.live_tables
import app.models
import app.models.board
import app.models.tournament
import app.permissions
import app.practice
from app.views import Forbid
from app.views.misc import AuthedHttpRequest, logged_in_as_player_required

logger = logging.getLogger(__name__)

ROOM_CAPACITY_PLAYERS = 4
ROOM_BOARD_CHOICES = (4, 8, 12, 16)


def _room_by_code(code: str) -> app.models.Tournament:
    return get_object_or_404(
        app.models.Tournament, join_code=code.strip().upper(), is_private=True
    )


def _ensure_seat_rows(tournament: app.models.Tournament) -> None:
    """Every private room has exactly four seat rows, created on first use.

    Rooms that predate seats have signups instead, so seat those pairs the same
    way once, when the rows are first created.
    """
    if tournament.room_seats.count() >= ROOM_CAPACITY_PLAYERS:
        return
    for seat in app.models.RoomSeat.SEATS:
        app.models.RoomSeat.objects.get_or_create(tournament=tournament, seat=seat)

    if tournament.room_seats.filter(player__isnull=False).exists():
        return

    pairs: list[tuple[app.models.Player, app.models.Player]] = []
    seen: set[int] = set()
    for signup in (
        app.models.TournamentSignup.objects.filter(tournament=tournament)
        .select_related("player__partner__user", "player__user")
        .order_by("player__user__username")
    ):
        player = signup.player
        if player.pk in seen or player.partner_id is None or player.partner is None:
            continue
        seen.update({player.pk, player.partner.pk})
        pairs.append((player, player.partner))

    for seats, pair in zip((("N", "S"), ("E", "W")), pairs):
        for seat, occupant in zip(seats, pair):
            app.models.RoomSeat.objects.filter(
                tournament=tournament, seat=seat
            ).update(player=occupant)


def _seats_for(tournament: app.models.Tournament) -> dict[str, app.models.Player | None]:
    """seat letter -> the player sitting there, or None.

    Returned in table order (N, E, S, W) so "the first free seat" is predictable.
    """
    _ensure_seat_rows(tournament)
    rows = {
        row.seat: row.player
        for row in tournament.room_seats.select_related("player__user").all()
    }
    return {seat: rows.get(seat) for seat in app.models.RoomSeat.SEATS}


def _seat_of(tournament: app.models.Tournament, player: app.models.Player | None) -> str | None:
    if player is None:
        return None
    for seat, occupant in _seats_for(tournament).items():
        if occupant is not None and occupant.pk == player.pk:
            return seat
    return None


def _claim_seat(
    tournament: app.models.Tournament, player: app.models.Player, seat: str
) -> None:
    """Sit `player` at `seat`, freeing whatever seat they were in before."""
    seat = seat.upper()
    if seat not in app.models.RoomSeat.SEATS:
        raise ValueError("没有这个座位。")
    if not app.permissions.may_play(player):
        raise ValueError("裁判不能上桌打牌；想打牌请先在管理台变回普通用户。")
    hand = player.current_hand
    if hand is not None and not hand.is_complete:
        # A pointer at a *finished* hand is just a stale seat pointer (the clock
        # clears those); only a hand still being played should block a seat.
        raise ValueError("你还在另一局牌里；先离开那张牌桌再来这个房间。")

    _ensure_seat_rows(tournament)
    with transaction.atomic():
        current = _seat_of(tournament, player)
        if current == seat:
            return
        target = (
            app.models.RoomSeat.objects.select_for_update()
            .filter(tournament=tournament, seat=seat)
            .first()
        )
        assert target is not None
        if target.player is not None and target.player.pk != player.pk:
            raise ValueError(f"{app.models.RoomSeat.SEAT_LABELS[seat]}已经有人了。")
        if current is not None:
            app.models.RoomSeat.objects.filter(
                tournament=tournament, seat=current
            ).update(player=None)
        target.player = player
        target.save(update_fields=["player"])


def _owner_of(tournament: app.models.Tournament) -> app.models.Player | None:
    """Who runs the room: whoever created it, or (for older rooms) the first seated."""
    if tournament.room_owner_id is not None:
        return tournament.room_owner
    seated = [
        row.player
        for row in tournament.room_seats.select_related("player").filter(
            player__isnull=False
        )
        if row.player is not None
    ]
    return min(seated, key=lambda p: p.pk) if seated else None


def _is_in_room(tournament: app.models.Tournament, player: app.models.Player | None) -> bool:
    return _seat_of(tournament, player) is not None


def _room_state_token(
    *, tournament: app.models.Tournament, seats: dict, viewer
) -> str:
    """A cheap fingerprint of everything the room page shows."""
    parts = [
        ",".join(
            f"{seat}:{player.pk if player is not None else ''}"
            for seat, player in sorted(seats.items())
        ),
        f"started={int(bool(tournament.hands().exists()))}",
        f"deadline_passed={int(tournament.signup_deadline_has_passed())}",
        f"paused={int(tournament.is_paused)}",
        f"complete={int(tournament.is_complete)}",
        f"hands={tournament.hands().count()}",
        f"viewer_hand={getattr(viewer, 'current_hand_id', None) or ''}",
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _redirect_for(tournament: app.models.Tournament, viewer) -> str | None:
    """Where this viewer should be instead of the room page, if anywhere."""
    if (
        viewer is not None
        and viewer.current_hand is not None
        and viewer.current_hand.board.tournament_id == tournament.pk
    ):
        return reverse("app:hand-dispatch", kwargs={"pk": viewer.current_hand.pk})
    return None


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_create_view(request: AuthedHttpRequest) -> HttpResponse:
    player = request.user.player
    assert player is not None

    if not app.permissions.may_play(player):
        django_web_messages.warning(
            request, "裁判不能开房间打牌；先在管理台把变回普通用户再来。"
        )
        return HttpResponseRedirect(reverse("app:lobby"))

    if player.currently_seated:
        django_web_messages.warning(request, "你正在一局牌里，打完或退出后再开房间。")
        return HttpResponseRedirect(reverse("app:lobby"))

    tournament = app.models.Tournament.objects.create_private_room()
    tournament.room_owner = player
    tournament.save(update_fields=["room_owner"])
    _ensure_seat_rows(tournament)
    _claim_seat(tournament, player, "N")

    return HttpResponseRedirect(reverse("app:room", kwargs={"code": tournament.join_code}))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_join_view(request: AuthedHttpRequest) -> HttpResponse:
    code = (request.POST.get("code") or "").strip().upper()
    if not code:
        django_web_messages.warning(request, "请输入房间号。")
        return HttpResponseRedirect(reverse("app:lobby"))

    tournament = app.models.Tournament.objects.filter(
        join_code=code, is_private=True, completed_at__isnull=True
    ).first()
    if tournament is None:
        django_web_messages.error(request, f"没有找到房间 {code}，检查一下房间号。")
        return HttpResponseRedirect(reverse("app:lobby"))

    player = request.user.player
    assert player is not None

    if not app.permissions.may_play(player):
        django_web_messages.warning(
            request, "裁判不能上桌打牌；想打牌请先在管理台变回普通用户。"
        )
        return HttpResponseRedirect(reverse("app:lobby"))

    if tournament.signup_deadline_has_passed() or tournament.hands().exists():
        django_web_messages.warning(request, f"房间 {code} 已经开赛了。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    if not _is_in_room(tournament, player):
        seats = _seats_for(tournament)
        free = next((seat for seat, occupant in seats.items() if occupant is None), None)
        if free is None:
            django_web_messages.warning(request, f"房间 {code} 已经坐满了。")
            return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))
        try:
            _claim_seat(tournament, player, free)
        except ValueError as e:
            django_web_messages.warning(request, str(e))

    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_seat_view(request: AuthedHttpRequest, code: str, seat: str) -> HttpResponse:
    """Move to a free seat (or take one when you have none)."""
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    if tournament.hands().exists() or tournament.signup_deadline_has_passed():
        django_web_messages.warning(request, "已经开赛了，不能换座位。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    # Clicking a free seat is also how somebody joins the room for the first time.
    if not _is_in_room(tournament, player) and any(
        occupant is None for occupant in _seats_for(tournament).values()
    ):
        pass

    try:
        _claim_seat(tournament, player, seat)
    except ValueError as e:
        django_web_messages.warning(request, str(e))
    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))


def room_state_view(request, code: str) -> JsonResponse:
    """What the room page polls so it doesn't need a manual refresh."""
    tournament = _room_by_code(code)
    viewer: app.models.Player | None = getattr(request.user, "player", None)

    return JsonResponse(
        {
            "state": _room_state_token(
                tournament=tournament, seats=_seats_for(tournament), viewer=viewer
            ),
            "redirect": _redirect_for(tournament, viewer),
        }
    )


def room_view(request, code: str) -> HttpResponse:
    tournament = _room_by_code(code)

    viewer: app.models.Player | None = getattr(request.user, "player", None)

    if (redirect_url := _redirect_for(tournament, viewer)) is not None:
        return HttpResponseRedirect(redirect_url)

    seats = _seats_for(tournament)
    occupied = sum(1 for player in seats.values() if player is not None)
    is_started = tournament.signup_deadline_has_passed() or tournament.hands().exists()
    viewer_seat = _seat_of(tournament, viewer)

    members = _members_of(tournament) if tournament.is_complete else []
    can_play_again = (
        tournament.is_complete
        and viewer is not None
        and any(member.pk == viewer.pk for member in members)
    )

    hands = []
    if is_started:
        hands = list(
            tournament.hands()
            .select_related("board")
            .order_by("board__display_number", "table_display_number")
        )

    seat_rows = [
        {
            "seat": seat,
            "label": app.models.RoomSeat.SEAT_LABELS[seat],
            "player": seats.get(seat),
            "side": 1 if seat in ("N", "S") else 2,
            "is_mine": viewer is not None
            and seats.get(seat) is not None
            and seats[seat].pk == viewer.pk,
        }
        for seat in app.models.RoomSeat.SEATS
    ]

    context = {
        "code": tournament.join_code,
        "tournament": tournament,
        "seat_rows": seat_rows,
        "viewer_seat": viewer_seat,
        "occupied": occupied,
        "capacity": ROOM_CAPACITY_PLAYERS,
        "is_started": is_started,
        "is_paused": tournament.is_paused,
        "hands": hands,
        "live_hands": app.live_tables.live_hand_rows(tournament, viewer),
        "can_start": (
            not is_started
            and viewer_seat is not None
            and occupied >= ROOM_CAPACITY_PLAYERS
        ),
        "missing_players": max(0, ROOM_CAPACITY_PLAYERS - occupied),
        "boards_per_round": tournament.boards_per_round_per_table,
        "first_board_number": tournament.first_board_number,
        "pool_numbers": app.models.board.pool_numbers(),
        "last_board_number": tournament.first_board_number
        + tournament.boards_per_round_per_table
        - 1,
        "room_owner": _owner_of(tournament),
        "is_owner": viewer is not None
        and _owner_of(tournament) is not None
        and _owner_of(tournament).pk == viewer.pk,
        "board_choices": ROOM_BOARD_CHOICES,
        "invite_url": request.build_absolute_uri(
            reverse("app:room", kwargs={"code": tournament.join_code})
        ),
        "state_url": reverse("app:room-state", kwargs={"code": tournament.join_code}),
        "state_token": _room_state_token(tournament=tournament, seats=seats, viewer=viewer),
        "is_complete": tournament.is_complete,
        "members": members,
        "can_play_again": can_play_again,
        "scoreboard": (
            tournament.final_scoreboard() if tournament.is_complete else None
        ),
        "tournament_url": reverse("app:tournament", kwargs={"pk": tournament.pk}),
    }
    return TemplateResponse(request, "room.html", context=context)


def _members_of(tournament: app.models.Tournament) -> list[app.models.Player]:
    """Everybody who was in this room, whether or not play has started."""
    seen: dict[int, app.models.Player] = {}
    for hand in tournament.hands().select_related("North", "East", "South", "West"):
        for attribute in app.models.common.attribute_names:
            player = getattr(hand, attribute)
            seen[player.pk] = player
    if seen:
        return list(seen.values())

    for row in tournament.room_seats.select_related("player__user").all():
        if row.player is not None:
            seen[row.player.pk] = row.player
    return list(seen.values())


def _apply_chosen_seats(
    tournament: app.models.Tournament, seats: dict[str, app.models.Player]
) -> None:
    """Make the dealt hands match the seats people picked.

    The movement assigns the two pairs to North/South and East/West in signup order,
    which has nothing to do with where people chose to sit.  Both pairs are already
    partnerships, so we just write the chosen four players into the four directions.
    """
    wanted = dict(
        North_id=seats["N"].pk,
        East_id=seats["E"].pk,
        South_id=seats["S"].pk,
        West_id=seats["W"].pk,
    )
    wanted_pks = set(wanted.values())

    for hand in tournament.hands():
        current = dict(
            North_id=hand.North_id,
            South_id=hand.South_id,
            East_id=hand.East_id,
            West_id=hand.West_id,
        )
        if set(current.values()) != wanted_pks or current == wanted:
            continue
        if hand.calls.exists():
            # Should not happen: the room applies seats before letting any computer
            # seat bid.  If it does, those calls stay positional and would be read
            # as bids by whoever ends up in that seat.
            logger.warning("%s already has bids; reseating it would reattribute them", hand)
        app.models.Hand.objects.filter(pk=hand.pk).update(**wanted)

def _spare_bot(tournament: app.models.Tournament) -> app.models.Player:
    """An idle synthetic player that is not already sitting at a table."""
    busy = set(
        app.models.RoomSeat.objects.filter(tournament__completed_at__isnull=True)
        .exclude(player__isnull=True)
        .values_list("player_id", flat=True)
    )
    spare = (
        app.models.Player.objects.filter(
            synthetic=True, partner__isnull=True, current_hand__isnull=True
        )
        .exclude(pk__in=busy)
        .order_by("pk")
        .first()
    )
    if spare is not None:
        return spare
    return app.models.Player.objects.create_synthetic()

@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_bot_view(request: AuthedHttpRequest, code: str, seat: str) -> HttpResponse:
    """Owner-only: drop a computer into a free seat, or take it back out."""
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    owner = _owner_of(tournament)
    if owner is None or owner.pk != player.pk:
        django_web_messages.warning(request, "只有房主能安排电脑。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    if tournament.hands().exists() or tournament.signup_deadline_has_passed():
        django_web_messages.warning(request, "已经开赛了，不能再改座位。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    seat = seat.upper()
    if seat not in app.models.RoomSeat.SEATS:
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    row = app.models.RoomSeat.objects.filter(tournament=tournament, seat=seat).first()
    if row is None:
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    if row.player is not None and not row.player.synthetic:
        django_web_messages.warning(
            request, f"{app.models.RoomSeat.SEAT_LABELS[seat]}坐着真人，不能放电脑。"
        )
    elif row.player is not None and row.player.synthetic:
        row.player = None
        row.save(update_fields=["player"])
    else:
        row.player = _spare_bot(tournament)
        row.save(update_fields=["player"])

    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_boards_view(request: AuthedHttpRequest, code: str) -> HttpResponse:
    """Pick how many boards this room plays (4 / 8 / 12 / 16), before it starts."""
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    if _owner_of(tournament) is None or _owner_of(tournament).pk != player.pk:
        django_web_messages.warning(request, "只有房主能决定打几副。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    if tournament.hands().exists() or tournament.signup_deadline_has_passed():
        django_web_messages.warning(request, "已经开赛了，改不了副数。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    try:
        boards = int(request.POST.get("boards") or 0)
    except ValueError:
        boards = 0
    if boards not in ROOM_BOARD_CHOICES:
        django_web_messages.warning(request, "副数只能是 4、8、12 或 16。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    first_board = tournament.first_board_number
    raw_first = (request.POST.get("first_board") or "").strip()
    if raw_first:
        try:
            first_board = int(raw_first)
        except ValueError:
            first_board = 0
        if not (1 <= first_board <= 100):
            django_web_messages.warning(request, "起始牌副要在 1 到 100 之间。")
            return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    available = app.models.board.pool_numbers()
    if available:
        wanted = range(first_board, first_board + boards)
        missing = [n for n in wanted if n not in set(available)]
        if missing:
            django_web_messages.warning(
                request,
                "牌副库目前只有第 {lo}–{hi} 副，第 {missing} 副不存在；"
                "请先在「牌副管理」生成，或改用库里有的编号。".format(
                    lo=available[0],
                    hi=available[-1],
                    missing="、".join(str(n) for n in missing),
                ),
            )
            return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    tournament.boards_per_round_per_table = boards
    tournament.first_board_number = first_board
    tournament.total_boards_per_pair = boards
    tournament.save(
        update_fields=[
            "boards_per_round_per_table",
            "first_board_number",
            "total_boards_per_pair",
        ]
    )
    # The movement caches the board layout; it has to be rebuilt with the new count.
    tournament.invalidate_movement_cache()

    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_start_view(request: AuthedHttpRequest, code: str) -> HttpResponse:
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    if _seat_of(tournament, player) is None:
        return Forbid("只有坐在房间里的牌手才能开赛。")

    if tournament.is_complete or tournament.hands().exists():
        django_web_messages.info(request, "这个房间已经开赛了。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    seats = _seats_for(tournament)
    missing = [seat for seat, occupant in seats.items() if occupant is None]
    if missing:
        django_web_messages.warning(
            request,
            f"还差 {len(missing)} 个人（{'、'.join(app.models.RoomSeat.SEAT_LABELS[s] for s in missing)}空着），坐满再开赛。",
        )
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    north, east, south, west = seats["N"], seats["E"], seats["S"], seats["W"]
    assert north is not None and east is not None and south is not None and west is not None

    # A room's signups are an implementation detail, not a way in.  Clear any that
    # do not belong to the four seats (leftovers from the old direct-signup bug, or
    # from somebody poking the signup URL): otherwise they change the pair count and
    # the room silently never starts.
    occupant_pks = {north.pk, east.pk, south.pk, west.pk}
    stale_signups = app.models.TournamentSignup.objects.filter(tournament=tournament).exclude(
        player_id__in=occupant_pks
    )
    if stale_signups.exists():
        stale_signups.delete()
        tournament.invalidate_movement_cache()

    # Re-pairing the seats must not quietly pull somebody out of another event:
    # break_partnership() deletes their signups there.  Refuse, and say who.
    for occupant in (north, east, south, west):
        other_signup = (
            app.models.TournamentSignup.objects.filter(
                player=occupant, tournament__completed_at__isnull=True
            )
            .exclude(tournament=tournament)
            .select_related("tournament")
            .first()
        )
        if other_signup is not None:
            django_web_messages.warning(
                request,
                f"{occupant.name} 还报名着第{other_signup.tournament.display_number}场，"
                "先退出那场再开这个房间。",
            )
            return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    tournament.total_boards_per_pair = tournament.boards_per_round_per_table
    tournament.board_deals = app.models.board.freeze_deals(
        tournament=tournament,
        first_board_number=tournament.first_board_number,
        count=tournament.boards_per_round_per_table,
    )
    tournament.save(update_fields=["total_boards_per_pair", "board_deals"])

    try:
        with transaction.atomic():
            for a, b in ((north, south), (east, west)):
                if a.partner_id == b.pk:
                    continue
                if a.partner_id is not None:
                    a.break_partnership()
                if b.partner_id is not None:
                    b.break_partnership()
                a.partner_with(b)

            tournament.sign_up_player_and_partner(north)
            tournament.sign_up_player_and_partner(east)

            tournament.signup_deadline = timezone.now()
            tournament.save()
            # No bids yet: the chosen seats are applied below, and only then may the
            # computer seats answer.  Advancing first would leave calls that belong
            # to the movement's seating, which we are about to overwrite.
            app.lifecycle.start_tournament(tournament, advance_bots=False)
    except (
        app.models.tournament.TournamentSignupError,
        app.models.PartnerException,
        app.models.HandError,
    ) as e:
        django_web_messages.error(request, f"开赛失败：{e}")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    _apply_chosen_seats(tournament, seats)

    # Somebody has to move first; when that seat is a computer, let it answer now
    # rather than waiting for a human action that will never come.
    try:
        app.practice.advance_bots_for_tournament(tournament)
    except Exception:  # pragma: no cover - never fail the start over a bot bug
        logger.exception("Bots failed to open %s", tournament)

    player.refresh_from_db()
    if player.current_hand is not None:
        return HttpResponseRedirect(
            reverse("app:hand-dispatch", kwargs={"pk": player.current_hand.pk})
        )
    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_again_view(request: AuthedHttpRequest, code: str) -> HttpResponse:
    """打完一局，用同一批人、同一个房间号再来一局。"""
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    members = _members_of(tournament)
    if player.pk not in {member.pk for member in members}:
        return Forbid("只有这个房间里的人才能再来一局。")

    if not tournament.is_complete:
        django_web_messages.info(request, "这一局还没结束，不用重开。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    seats: dict[str, app.models.Player] = {}
    last_hand = tournament.hands().order_by("-pk").first()
    if last_hand is not None:
        seats = {
            "N": last_hand.North,
            "E": last_hand.East,
            "S": last_hand.South,
            "W": last_hand.West,
        }

    try:
        with transaction.atomic():
            tournament.join_code = None
            tournament.save(update_fields=["join_code"])
            new_room = app.models.Tournament.objects.create_private_room(
                join_code=code,
                boards_per_round_per_table=tournament.boards_per_round_per_table,
                first_board_number=tournament.first_board_number,
                total_boards_per_pair=tournament.boards_per_round_per_table,
            )
            # Keep whoever ran the previous round as the owner: creating the room with
            # no owner would silently promote whichever member has the lowest pk.
            if (owner := _owner_of(tournament)) is not None:
                new_room.room_owner = owner
                new_room.save(update_fields=["room_owner"])
            _ensure_seat_rows(new_room)
            for seat, occupant in seats.items():
                _claim_seat(new_room, occupant, seat)
    except (app.models.tournament.TournamentSignupError, ValueError) as e:
        django_web_messages.error(request, f"再来一局失败：{e}")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    django_web_messages.success(request, f"房间 {code} 又开了一局，等人齐就能开始。")
    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_leave_view(request: AuthedHttpRequest, code: str) -> HttpResponse:
    """Leave before the room starts. Once it starts, use the hand's leave button."""
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    if tournament.hands().exists():
        django_web_messages.warning(request, "已经开赛了，请用牌桌上的“离开牌桌”。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    app.models.RoomSeat.objects.filter(tournament=tournament, player=player).update(
        player=None
    )

    django_web_messages.info(request, f"你离开了房间 {code}。")
    return HttpResponseRedirect(reverse("app:lobby"))
