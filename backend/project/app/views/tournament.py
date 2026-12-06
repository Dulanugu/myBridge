import datetime
import functools
import hashlib
import logging
import math
from typing import Any, cast

import django.contrib.messages as django_web_messages
import django.db.models
import django_tables2 as tables
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Value, When
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.views.decorators.http import require_http_methods

import app.director_laws
import app.lifecycle
import app.live_tables
import app.models
import app.models.board
import app.models.official
import app.models.tournament
import app.permissions
import app.rendering
from app.utils.movements import Movement, _group_letter
from app.views import Forbid
from app.views.misc import AuthedHttpRequest

from .misc import logged_in_as_player_required

logger = logging.getLogger(__name__)

_DEADLINE_CHOICES = {
    30: "30 分钟后",
    60: "1 小时后",
    120: "2 小时后",
    240: "4 小时后",
    1440: "明天这个时候",
}


def annotate_grid_with_hand_links(
    request: AuthedHttpRequest, t: app.models.Tournament, mvmt: Movement
) -> dict[str, Any]:
    tabulate_me = mvmt.tabulate_me()
    annotated_rows = []
    for zb_table, row in enumerate(tabulate_me["rows"]):
        annotated_row = []
        for one_based_round, column in enumerate(row):
            # the first entry here is just the table number.
            if one_based_round == 0:
                annotated_column = column
            else:
                annotated_column = format_html(
                    "<a href='{}'>{}</a>",
                    reverse(
                        "app:hands-by-table-and-board-group",
                        kwargs=dict(
                            tournament_pk=t.pk,
                            table_display_number=zb_table + 1,
                            board_group=_group_letter(one_based_round - 1),
                        ),
                    ),
                    column,
                )

            annotated_row.append(annotated_column)
        annotated_rows.append(annotated_row)
    return {"rows": annotated_rows, "headers": tabulate_me["headers"]}


# The ACBL publishes the laws as one PDF and nothing finer, so the best we can do is
# ask the reader's PDF viewer to open it at the right page.  Page 41 is printed page 17,
# where Law 12C2(a) -- the artificial adjusted score, in the very words below -- begins.
# Chrome and Firefox honour `#page=`; a viewer that doesn't will simply open page one,
# which is a worse answer rather than a broken one.
#
# This file is byte-for-byte the copy in `docs/Laws-of-Duplicate-Bridge.pdf`, so if the
# page ever looks wrong, check that ACBL hasn't quietly replaced it with a new edition:
# `shasum -a 256` the two and see.
LAW_12C2A_URL = "https://web2.acbl.org/documentlibrary/play/Laws-of-Duplicate-Bridge.pdf#page=41"


def _adjusted_score_explanation(t: app.models.Tournament) -> str:
    """Why some of these scores weren't earned at the table, or "" if they all were.

    Worth saying out loud: a pair who barely played can appear in the standings, and a
    pair who played everything can find a board they never got the chance to play sitting
    in their total.  Neither looks like an honest score until you know Law 12 is at work.
    """
    unplayable = t.hands().filter(abandoned_because__isnull=False).count()
    if not unplayable:
        return ""

    return format_html(
        "本场有 {} 副牌没有结果，没人能和这些牌上的成绩比较。按"
        ' <a href="{}">规则第 12 条</a> 改为判给人工调整分：'
        "责任方得 40%，无责任方得 60%，双方都无责任则各得 50%。"
        "这些调整分已经计入上面的总分。",
        unplayable,
        LAW_12C2A_URL,
    )


class MatchpointScoreTable(tables.Table):
    _current_viewer: app.models.Player | None = None

    # The rows are pairs, so the two name columns are the halves of one -- "Pair1" and
    # "Pair2", which django-tables2 would otherwise derive from these attribute names,
    # read as though each row held two partnerships.
    #
    # Every column here sorts on something other than what it displays, because what
    # they display is either markup or a formatted string.  Sorting on the cell itself
    # ordered the names by the player link's primary key as text ("/player/11/" between
    # "/player/1/" and "/player/3/"), and would put "100%" ahead of "42%".
    rank = tables.Column(verbose_name="名次", orderable=False, empty_values=())
    pair1 = tables.Column(verbose_name="牌手 1", order_by=("pair1_name", "pair2_name"))
    pair2 = tables.Column(verbose_name="牌手 2", order_by=("pair2_name", "pair1_name"))
    boards_played = tables.Column(verbose_name="已打", orderable=False)
    matchpoints = tables.Column(verbose_name="比赛分")
    percentage = tables.Column(order_by="percentage_value", verbose_name="百分比")

    class Meta:
        row_attrs = {
            "data-pair1-name": lambda record: record.get("pair1_name", ""),
            "data-pair2-name": lambda record: record.get("pair2_name", ""),
            "class": lambda record: _get_row_class(record),
        }

    def __init__(self, *args: Any, viewer: app.models.Player | None = None, **kwargs: Any) -> None:
        # Store viewer as a class variable so the lambda can access it
        MatchpointScoreTable._current_viewer = viewer
        super().__init__(*args, **kwargs)


def _get_row_class(record: dict[str, Any]) -> str:
    """Helper function to determine row class based on viewer."""
    viewer = getattr(MatchpointScoreTable, "_current_viewer", None)
    if viewer is not None:
        pair1_name = record.get("pair1_name")
        pair2_name = record.get("pair2_name")
        viewer_name = viewer.name
        if pair1_name == viewer_name or pair2_name == viewer_name:
            return "viewer-row"
    return ""


def _tournament_state_token(
    tournament: app.models.Tournament, viewer: app.models.Player | None
) -> str:
    """Fingerprint of what the tournament page shows about *other* people.

    The page polls `/tournament/<pk>/state/` and reloads when this changes, so it
    picks up somebody signing up, a director pausing, or play starting without a
    manual refresh.
    """
    signups = sorted(
        app.models.TournamentSignup.objects.filter(tournament=tournament).values_list(
            "player_id", flat=True
        )
    )
    parts = [
        str(tournament.pk),
        tournament.status_str(),
        f"paused={int(tournament.is_paused)}",
        f"complete={int(tournament.is_complete)}",
        f"hands={tournament.hands().count()}",
        "signups=" + ",".join(str(pk) for pk in signups),
        f"viewer_hand={getattr(viewer, 'current_hand_id', None) or ''}",
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _tournament_redirect_for(
    tournament: app.models.Tournament, viewer: app.models.Player | None
) -> str | None:
    """Send a viewer who has been seated straight to their hand."""
    if (
        viewer is not None
        and viewer.current_hand is not None
        and viewer.current_hand.board.tournament_id == tournament.pk
    ):
        return reverse("app:hand-dispatch", kwargs={"pk": viewer.current_hand.pk})
    return None


def tournament_state_view(request, pk: str) -> JsonResponse:
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    viewer: app.models.Player | None = getattr(request.user, "player", None)
    return JsonResponse(
        {
            "state": _tournament_state_token(tournament, viewer),
            "redirect": _tournament_redirect_for(tournament, viewer),
        }
    )


def _signed_up_pair_rows(t: app.models.Tournament) -> list[dict[str, app.models.Player | None]]:
    """One row per pair, for the 已报名牌手 table.

    Both partners have their own signup row, so walking the signups directly shows
    every pair twice ("A / B" and then "B / A").  A player signed up without a
    partner (which a stale partnership can leave behind) still gets a row, with the
    partner column empty.
    """
    rows: list[dict[str, app.models.Player | None]] = []
    seen: set[int] = set()
    for p in t.signed_up_players().select_related("partner"):
        if p.pk in seen:
            continue
        rows.append({"player": p, "partner": p.partner})
        seen.add(p.pk)
        if p.partner is not None:
            seen.add(p.partner_id)
    return rows


def _seat_rows_for(
    t: app.models.Tournament, viewer: app.models.Player | None
) -> list[dict[str, Any]]:
    """The four-seat picker for a four-human event; [] when seats aren't up to us.

    Four humans is one table and two pairs, so a seat choice is a real choice: the
    two of a pair swap North/South (or East/West), or swap sides with the other
    pair.  Anything bigger is seated by the movement and gets no picker.
    """
    if t.status() is not app.models.tournament.OpenForSignup:
        return []
    seat_map = t.four_player_seat_map()
    if seat_map is None:
        return []

    occupied = {p.pk for p in seat_map.values()}
    viewer_pk = viewer.pk if viewer is not None else None
    partner_pk = viewer.partner_id if viewer is not None else None
    can_choose = viewer_pk in occupied and partner_pk in occupied

    rows: list[dict[str, Any]] = []
    for seat in app.models.RoomSeat.SEATS:
        occupant = seat_map[seat]
        is_mine = occupant.pk == viewer_pk
        rows.append(
            {
                "seat": seat,
                "label": app.models.RoomSeat.SEAT_LABELS[seat],
                "player": occupant,
                "is_mine": is_mine,
                "can_take": can_choose and not is_mine,
                "action": "和搭档换" if occupant.pk == partner_pk else "换到这边",
            }
        )
    return rows


def tournament_view(request: AuthedHttpRequest, pk: str) -> TemplateResponse:
    viewer: app.models.Player | None = getattr(request.user, "player", None)

    t: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    if t.is_private and not t.is_complete:
        # 私人房间有自己的页面（邀请码、座位、开赛按钮）。
        return HttpResponseRedirect(
            reverse("app:room", kwargs={"code": t.join_code})
        )
    signed_up_pairs = list(t.signed_up_pairs())
    context = {
        "tournament": t,
        "state_url": reverse("app:tournament-state", kwargs={"pk": t.pk}),
        "state_token": _tournament_state_token(t, viewer),
        "button": "",
        "comment": "",
        "signup_hint": "",
        "signed_up_pair_rows": _signed_up_pair_rows(t),
        "seat_rows": _seat_rows_for(t, viewer),
        "signup_pair_count": len(signed_up_pairs),
        "signup_table_count": (len(signed_up_pairs) + 1) // 2,
        "can_start": False,
        "start_hint": "",
        "can_direct": app.permissions.is_director(viewer),
        "live_hands": app.live_tables.live_hand_rows(t, viewer),
        "scoreboard": t.final_scoreboard() if t.is_complete else None,
        "can_delete": not t.is_private
        and app.permissions.may_delete_tournament(t, request.user, viewer),
        "is_paused": t.is_paused,
        "movement_error": "",
    }
    if t.signup_deadline_has_passed():
        # Only display the movement if every board in the tournament was assigned a group -- otherwise it's an old
        # tournament that didn't have a movement
        if not t.board_set.filter(group__isnull=True).exists():
            try:
                movement = t.get_movement()
            except app.models.tournament.NoPairs:
                pass
            except AssertionError:
                # A tournament whose pairs do not pair up (somebody withdrew after the
                # signup deadline, say) cannot lay out a movement.  That is a bad state
                # for the event, not a reason for a 500 page.
                logger.exception("Could not build a movement for %s", t)
                context["movement_error"] = (
                    "这场比赛的对数不完整（有人退赛或数据不完整），暂时无法显示轮转和成绩。"
                )
            else:
                context["movement_boards_per_round"] = movement.boards_per_round_per_table
                tab_dict = annotate_grid_with_hand_links(request, t, movement)
                context["movement_headers"] = tab_dict["headers"]
                context["movement_rows"] = tab_dict["rows"]

                if t.hands().exists():
                    scores = t.matchpoints_by_pair()

                    # Every pair that is seated in the event, not only the ones who
                    # already have a result: during play the others must still show up
                    # in the table (with no boards counted yet).
                    hands = list(
                        t.hands().select_related(
                            "board",
                            "North__user",
                            "East__user",
                            "South__user",
                            "West__user",
                        )
                    )

                    all_pairs = list(scores)
                    seen_pairs = set(scores)
                    for hand in hands:
                        for pair in (
                            (hand.North, hand.South),
                            (hand.East, hand.West),
                        ):
                            if pair not in seen_pairs:
                                seen_pairs.add(pair)
                                all_pairs.append(pair)

                    boards_by_pair: dict[tuple[Any, Any], int] = {}
                    for hand in hands:
                        if not hand.is_complete:
                            continue
                        for pair in (
                            (hand.North, hand.South),
                            (hand.East, hand.West),
                        ):
                            boards_by_pair[pair] = boards_by_pair.get(pair, 0) + 1

                    l_o_d = []
                    for pair in all_pairs:
                        player1 = pair[0]  # Player object
                        player2 = pair[1]  # Player object
                        score = scores.get(pair, (0.0, float("nan")))
                        numeric_score = score[1]

                        if math.isnan(numeric_score):
                            string_score = "—"
                        else:
                            string_score = f"{int(round(numeric_score))}%"

                        l_o_d.append(
                            {
                                "pair1": app.rendering.player_link(player1),
                                "pair2": app.rendering.player_link(player2),
                                "pair1_name": player1.name,  # Plain name for comparison
                                "pair2_name": player2.name,  # Plain name for comparison
                                "matchpoints": round(score[0], 1),
                                "boards_played": boards_by_pair.get(pair, 0),
                                "percentage": string_score,
                                "percentage_value": -1.0
                                if math.isnan(numeric_score)
                                else numeric_score,
                            }
                        )

                    # Sort by percentage, not by matchpoints: a pair who missed a board
                    # through no fault of their own play for a smaller total, so their
                    # matchpoints aren't comparable with everyone else's.  A pair with no
                    # percentage at all (nothing to compare against) sorts last.
                    l_o_d.sort(key=lambda x: cast(float, x["percentage_value"]), reverse=True)

                    # Standard competition ranking: equal percentages share a place
                    # and the next pair skips ahead (1, 1, 3, ...).
                    last_value = None
                    last_rank = 0
                    for position, row in enumerate(l_o_d, start=1):
                        value = cast(float, row["percentage_value"])
                        if last_value is not None and value == last_value:
                            row["rank"] = last_rank
                        else:
                            row["rank"] = position
                            last_rank = position
                        last_value = value

                    context["adjusted_score_explanation"] = _adjusted_score_explanation(t)

                    context["matchpoint_score_table"] = MatchpointScoreTable(
                        l_o_d, request=request, viewer=viewer
                    )
        else:
            msg = f"{t} 是旧赛制：它的牌副没有分组，所以没有成绩可显示。"
            logger.info("%s", msg)
            context["missing_matchpoint_explanation"] = msg

    if (
        app.permissions.may_play(viewer)
        and viewer.partner is not None
        and not viewer.currently_seated
    ):
        viewer_signup = app.models.TournamentSignup.objects.filter(player=viewer, tournament=t)
        logger.debug("%s is currently signed up for %s", viewer.name, viewer_signup)

        if not viewer_signup.exists():
            logger.debug("#%s's status is %s", t.display_number, t.status())
            if t.status() is app.models.tournament.OpenForSignup:
                context["button"] = SafeString(
                    """<button class="btn btn-primary" type="submit">报名参赛</button>"""
                )

    # When there is no 报名 button, say why.  The three reasons are all things the
    # viewer can do something about, and hiding the button without a word reads as
    # "the site is broken".  The button itself is in the header; this goes beside it.
    if t.status() is app.models.tournament.OpenForSignup:
        if viewer is None:
            context["signup_hint"] = "登录后才能报名参赛。"
        elif not app.permissions.may_play(viewer):
            context["signup_hint"] = "裁判不参加比赛；想上场请让管理员把你变回普通用户。"
        elif viewer.partner is None:
            context["signup_hint"] = format_html(
                "报名以搭档为单位：先{}再回来报名。",
                format_html(
                    '<a href="{}?has_partner=False&exclude_me=True">找个搭档</a>',
                    reverse("app:players"),
                ),
            )
        elif viewer.currently_seated:
            context["signup_hint"] = "你现在还坐在牌桌上；离开牌桌后才能报名。"

    # The director starts the event, and only when there is a game to start.  No
    # computer pair is invented to fill an empty chair, so one pair alone cannot
    # begin; the button is there, disabled, with the reason next to it.
    can_manage_start = app.permissions.may_start_tournament(t, viewer)
    if can_manage_start and t.status() is app.models.tournament.OpenForSignup:
        pair_count = len(signed_up_pairs)
        context["can_start"] = pair_count >= 2 and pair_count % 2 == 0
        if not context["can_start"]:
            context["start_hint"] = (
                "还差一对（2 个人）才能开始。" if pair_count < 2 else "报名对数必须是偶数才能开始。"
            )

    return TemplateResponse(request=request, template="tournament.html", context=context)


@require_http_methods(["POST"])
@logged_in_as_player_required()
def tournament_signup_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    viewer = request.user.player
    assert viewer is not None

    t: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    if t.is_private:
        return Forbid("私人房间靠房间号加入，不用报名。")
    try:
        t.sign_up_player_and_partner(viewer)
    except app.models.tournament.TournamentSignupError as e:
        return Forbid(e)
    return HttpResponseRedirect(reverse("app:tournament", kwargs=dict(pk=t.pk)))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def tournament_seat_view(request: AuthedHttpRequest, pk: str, seat: str) -> HttpResponse:
    """Pick a seat in a four-human event, before the first card is dealt.

    North+South are one pair and East+West the other, so a click means one of two
    things: taking the partner's seat swaps the two of you, and taking a seat on the
    other side swaps the two *pairs* over.  Once play starts the hands are dealt and
    the choice would be a lie, so it closes then.
    """
    t: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    seat = seat.upper()
    seat_labels = app.models.RoomSeat.SEAT_LABELS
    redirect_url = reverse("app:tournament", kwargs={"pk": t.pk})

    if t.is_private:
        return Forbid("私人房间请在房间页换座位。")
    if seat not in app.models.RoomSeat.SEATS:
        return Forbid("没有这个座位。")
    if t.status() is not app.models.tournament.OpenForSignup or t.hands().exists():
        django_web_messages.warning(request, "已经开赛了，不能换座位。")
        return HttpResponseRedirect(redirect_url)

    seat_map = t.four_player_seat_map()
    if seat_map is None:
        return Forbid("只有 4 位真人（两队）的比赛才能选座位。")

    viewer = request.user.player
    assert viewer is not None
    if viewer.partner is None:
        return Forbid("你还没有搭档，换不了座位。")
    if viewer.pk not in {p.pk for p in seat_map.values()}:
        return Forbid("你不在这场比赛里。")

    sides = {"N": "NS", "S": "NS", "E": "EW", "W": "EW"}
    side_seats = {"NS": ("N", "S"), "EW": ("E", "W")}
    partner_seat = app.models.RoomSeat.PARTNER_SEAT[seat]

    my_side = sides[next(s for s, p in seat_map.items() if p.pk == viewer.pk)]
    target_side = sides[seat]

    new_map = dict(seat_map)
    if target_side == my_side:
        # Same side: the two of us change seats and nobody else moves.
        new_map[seat] = viewer
        new_map[partner_seat] = viewer.partner
    else:
        # The other pair takes the side we are leaving, keeping their own order.
        theirs = [seat_map[s] for s in side_seats[target_side]]
        new_map[side_seats[my_side][0]] = theirs[0]
        new_map[side_seats[my_side][1]] = theirs[1]
        new_map[seat] = viewer
        new_map[partner_seat] = viewer.partner

    with transaction.atomic():
        for s, player in new_map.items():
            app.models.RoomSeat.objects.update_or_create(
                tournament=t, seat=s, defaults={"player": player}
            )

    django_web_messages.success(
        request,
        f"换好了：你坐{seat_labels[seat]}家，搭档坐{seat_labels[partner_seat]}家。",
    )
    return HttpResponseRedirect(redirect_url)


def tournament_list_view(request: AuthedHttpRequest) -> TemplateResponse:
    now = timezone.now()

    BROWN = Value("background-color: sandybrown;")
    WHITE = Value("background-color: white;")
    all_ = app.models.Tournament.objects.filter(
        is_private=False, is_practice=False
    ).order_by(
        django.db.models.F("signup_deadline").desc(nulls_last=True)
    ).annotate(
        signup_deadline_style=Case(When(signup_deadline__lt=now, then=BROWN), default=WHITE),
        play_completion_deadline_style=Case(
            When(play_completion_deadline__lt=now, then=BROWN),
            default=WHITE,
        ),
    )

    context = {"tournament_list": all_, "description": "", "button": ""}

    # Several public tournaments may be open at once, so the button is always there.
    context["button"] = SafeString(
        """<a class="btn btn-primary" href="/tournament/new/">新建比赛</a>"""
    )

    return TemplateResponse(request=request, template="tournament_list.html", context=context)


@require_http_methods(["GET", "POST"])
@login_required
def new_tournament_view(request: AuthedHttpRequest) -> HttpResponse:
    """Create a public tournament: name it, pick the boards, set the signup window."""
    if request.method == "GET":
        return TemplateResponse(
            request,
            "tournament_new.html",
            context={
                "name": "",
                "boards": 4,
                "first_board": 1,
                "deadline_minutes": 60,
                "deadline_choices": _DEADLINE_CHOICES,
                "pool_numbers": app.models.board.pool_numbers(),
            },
        )

    errors: list[str] = []
    name = (request.POST.get("name") or "").strip()[:80]

    try:
        boards = int(request.POST.get("boards") or 0)
    except ValueError:
        boards = 0
    if not (1 <= boards <= 64):
        errors.append("打几副要在 1 到 64 之间。")

    try:
        first_board = int(request.POST.get("first_board") or 0)
    except ValueError:
        first_board = 0
    if not (1 <= first_board <= 100):
        errors.append("起始牌副要在 1 到 100 之间。")

    try:
        deadline_minutes = int(request.POST.get("deadline_minutes") or 0)
    except ValueError:
        deadline_minutes = 0
    if deadline_minutes not in _DEADLINE_CHOICES:
        errors.append("报名截止时间不对。")

    available = app.models.board.pool_numbers()
    if available:
        wanted = range(first_board, first_board + boards)
        missing = [n for n in wanted if n not in set(available)]
        if missing:
            errors.append(
                "牌副库目前只有第 {lo}–{hi} 副，第 {missing} 副不存在；"
                "请先在「牌副管理」生成，或改用库里有的编号。".format(
                    lo=available[0],
                    hi=available[-1],
                    missing="、".join(str(n) for n in missing),
                )
            )

    if errors:
        for message in errors:
            django_web_messages.error(request, message)
        return TemplateResponse(
            request,
            "tournament_new.html",
            context={
                "boards": boards or 4,
                "first_board": first_board or 1,
                "deadline_minutes": deadline_minutes or 60,
                "deadline_choices": _DEADLINE_CHOICES,
                "name": name,
                "pool_numbers": available,
            },
        )

    tournament = app.models.Tournament.objects.create(
        is_private=False,
        name=name,
        boards_per_round_per_table=boards,
        first_board_number=first_board,
        total_boards_per_pair=boards,
        signup_deadline=timezone.now() + datetime.timedelta(minutes=deadline_minutes),
        created_by=getattr(request.user, "player", None),
    )
    tournament.board_deals = app.models.board.freeze_deals(
        tournament=tournament, first_board_number=first_board, count=boards
    )
    tournament.save(update_fields=["board_deals"])

    creator = getattr(request.user, "player", None)
    if creator is not None and creator.partner is None:
        # 建了比赛却报不了名，是这里最容易踩的坑：报名要求有搭档。给一个电脑搭档，
        # 让人建完就能直接点「报名参赛」；真找到人之后可以再拆伙换掉。
        bot = creator.create_synthetic_partner()
        django_web_messages.info(
            request, f"你还没有搭档，先给你配了电脑搭档「{bot.name}」，你俩现在可以直接报名。"
        )

    django_web_messages.success(
        request, f"比赛「{tournament.short_string()}」建好了，可以报名了。"
    )
    return HttpResponseRedirect(
        reverse("app:tournament", kwargs={"pk": tournament.pk})
    )


@require_http_methods(["POST"])
@login_required
def tournament_delete_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    """Delete a public tournament you created (or any, if you are a director).

    Refuses once a single hand exists: deleting a played event would take its results
    with it, and a formal event's record has to outlive the button.
    """
    t: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    viewer: app.models.Player | None = getattr(request.user, "player", None)

    if t.is_private:
        return Forbid("私人房间请用房间页的退出/结束，不是这里删。")

    is_admin = app.permissions.is_admin(request.user)
    if not (is_admin or app.permissions.may_start_tournament(t, viewer)):
        return Forbid("只有建这场比赛的人、裁判或管理员能删除它。")

    if t.hands().exists() and not is_admin:
        django_web_messages.error(request, "这场已经发过牌了，不能删除。")
        return HttpResponseRedirect(reverse("app:tournament", kwargs={"pk": t.pk}))

    label = t.short_string()
    t.delete()
    django_web_messages.success(request, f"比赛「{label}」已删除。")
    return HttpResponseRedirect(reverse("app:tournament-list"))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def tournament_start_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    """Start a public tournament, on a director's say-so.

    No computer pairs are invented to fill the table: this refuses to start unless at
    least two pairs (an even number of them) have signed up, and the director or the
    person who created the event is the one who decides the moment has come.
    """
    t: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    if t.is_private:
        return Forbid("私人房间请在房间页点“开赛”。")

    viewer = request.user.player
    assert viewer is not None
    if not app.permissions.may_start_tournament(t, viewer):
        return Forbid("只有裁判或比赛创建者能开始比赛。")

    redirect_url = reverse("app:tournament", kwargs={"pk": pk})
    if t.completed_at is not None:
        django_web_messages.info(request, "这场比赛已经结束了，不能再开赛。")
        return HttpResponseRedirect(redirect_url)
    if t.status() is not app.models.tournament.OpenForSignup and t.hands().exists():
        django_web_messages.info(request, "这场比赛已经开始了。")
        return HttpResponseRedirect(redirect_url)

    pairs = list(t.signed_up_pairs())
    if len(pairs) < 2:
        django_web_messages.warning(request, "还差一对（2 个人）才能开始。")
        return HttpResponseRedirect(redirect_url)
    if len(pairs) % 2:
        django_web_messages.warning(request, "报名对数必须是偶数才能开始。")
        return HttpResponseRedirect(redirect_url)

    previous_deadline = t.signup_deadline
    t.signup_deadline = timezone.now()
    t.save(update_fields=["signup_deadline"])
    try:
        app.lifecycle.start_tournament(t)
    except app.models.HandError as e:
        # Somebody in the field is still playing elsewhere (typically a practice
        # hand). Put the deadline back so this is not left half-started, and say so.
        t.signup_deadline = previous_deadline
        t.save(update_fields=["signup_deadline"])
        django_web_messages.error(request, f"开不了赛：{e}")
        return HttpResponseRedirect(redirect_url)

    viewer.refresh_from_db()
    if viewer.current_hand is not None:
        return HttpResponseRedirect(
            reverse("app:hand-dispatch", kwargs={"pk": viewer.current_hand.pk})
        )
    return HttpResponseRedirect(redirect_url)


# ── 裁判台 ────────────────────────────────────────────────────────────────────


def _director_of(request: AuthedHttpRequest) -> app.models.Player | None:
    """The director behind this request, or None for anybody else."""
    player = getattr(request.user, "player", None)
    return player if app.permissions.is_director(player) else None


def director_required(view_function):
    """Only a Player with `is_director` may proceed. Everyone else gets a 403."""

    @functools.wraps(view_function)
    @login_required
    def wrapper(request: AuthedHttpRequest, *args, **kwargs) -> HttpResponse:
        if _director_of(request) is None:
            return Forbid("只有裁判能进这个页面。")
        return view_function(request, *args, **kwargs)

    return wrapper


@director_required
def director_dashboard_view(request: AuthedHttpRequest, pk: str) -> TemplateResponse:
    """Everything a director needs about one tournament, on one page."""
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    director = _director_of(request)

    hands = list(
        tournament.hands()
        .select_related(*app.models.common.attribute_names)
        .select_related("board")
        .order_by("board__display_number", "table_display_number")
    )
    adjustments = {
        a.hand_id: a
        for a in app.models.ScoreAdjustment.objects.filter(
            hand__board__tournament=tournament
        ).select_related("hand")
    }
    for hand in hands:
        adjustment = adjustments.get(hand.pk)
        hand.adjustment = adjustment  # type: ignore[attr-defined]
        hand.ns_prefill = adjustment.ns_percent if adjustment else 60  # type: ignore[attr-defined]
        hand.ew_prefill = adjustment.ew_percent if adjustment else 40  # type: ignore[attr-defined]
        hand.reason_prefill = adjustment.reason if adjustment else ""  # type: ignore[attr-defined]

    context = {
        "tournament": tournament,
        "is_paused": tournament.is_paused,
        "hands": hands,
        "actions": tournament.director_actions.select_related("hand", "actor")[:100],
        "director": director,
        "law_templates": app.director_laws.TEMPLATES,
        "default_law_key": app.director_laws.DEFAULT_TEMPLATE_KEY,
    }
    app.models.record_director_action(
        actor=director,
        kind=app.models.DirectorAction.KIND_VIEW_HAND,
        tournament=tournament,
        detail="打开裁判台",
        dedupe_seconds=300,
    )
    return TemplateResponse(request, "director_dashboard.html", context=context)


@require_http_methods(["POST"])
@director_required
def director_pause_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    director = _director_of(request)

    if tournament.pause():
        app.models.record_director_action(
            actor=director,
            kind=app.models.DirectorAction.KIND_PAUSE,
            tournament=tournament,
            detail="暂停比赛",
        )
        django_web_messages.success(request, "比赛已暂停。")
    else:
        django_web_messages.info(request, "比赛本来就暂停着，或者已经结束。")

    return redirect("app:director-dashboard", pk=tournament.pk)


@require_http_methods(["POST"])
@director_required
def director_resume_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    director = _director_of(request)

    if tournament.resume():
        app.models.record_director_action(
            actor=director,
            kind=app.models.DirectorAction.KIND_RESUME,
            tournament=tournament,
            detail="恢复比赛，截止时间顺延",
        )
        django_web_messages.success(request, "比赛已恢复，截止时间顺延了暂停的时长。")
    else:
        django_web_messages.info(request, "比赛本来就没暂停。")

    return redirect("app:director-dashboard", pk=tournament.pk)


@require_http_methods(["POST"])
@director_required
def director_kibitz_delay_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    """设置观战延迟：非参赛者看到的牌局停在 N 秒之前。"""
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    director = _director_of(request)

    try:
        delay = int(str(request.POST.get("kibitz_delay_seconds", "0")).strip() or "0")
    except ValueError:
        django_web_messages.error(request, "延迟得是整数秒，比如 30。")
        return redirect("app:director-dashboard", pk=tournament.pk)

    if not 0 <= delay <= 600:
        django_web_messages.error(request, "延迟只能在 0 到 600 秒之间。")
        return redirect("app:director-dashboard", pk=tournament.pk)

    tournament.kibitz_delay_seconds = delay
    tournament.save(update_fields=["kibitz_delay_seconds"])

    app.models.record_director_action(
        actor=director,
        kind=app.models.DirectorAction.KIND_KIBITZ_DELAY,
        tournament=tournament,
        detail=f"观战延迟设为 {delay} 秒",
    )
    django_web_messages.success(
        request,
        "观战延迟已保存。" if delay else "观战延迟已关闭，旁观者恢复实时观看。",
    )
    return redirect("app:director-dashboard", pk=tournament.pk)


def _parse_percentage(raw: str) -> float:
    return float(str(raw).strip().rstrip("%"))


@require_http_methods(["POST"])
@director_required
def director_adjust_view(request: AuthedHttpRequest, pk: str) -> HttpResponse:
    """人工改分：给出这一副南北/东西各得多少百分比，或撤销改分。"""
    hand: app.models.Hand = get_object_or_404(app.models.Hand, pk=pk)
    tournament = hand.board.tournament
    director = _director_of(request)

    if request.POST.get("action") == "clear":
        deleted, _ = app.models.ScoreAdjustment.objects.filter(hand=hand).delete()
        if deleted:
            app.models.record_director_action(
                actor=director,
                kind=app.models.DirectorAction.KIND_CLEAR_ADJUSTMENT,
                tournament=tournament,
                hand=hand,
                detail="撤销人工改分，恢复桌面结果",
            )
            django_web_messages.success(request, "已撤销这一副的改分。")
        else:
            django_web_messages.info(request, "这一副本来就没有改分。")
        return redirect("app:director-dashboard", pk=tournament.pk)

    law_template = app.director_laws.template_by_key(request.POST.get("template"))
    custom_note = (request.POST.get("reason") or "").strip()

    if law_template is not None and law_template.key != "custom":
        # 选了模板就以模板为准，裁判额外写的备注附在后面。
        ns_percent = law_template.ns_percent
        ew_percent = law_template.ew_percent
        law = law_template.law
        reason = law_template.reason
        if custom_note:
            reason = f"{reason} {custom_note}"
    else:
        try:
            ns_percent = _parse_percentage(request.POST.get("ns_percent", "60"))
            ew_percent = _parse_percentage(request.POST.get("ew_percent", "40"))
        except ValueError:
            django_web_messages.error(request, "百分比得是数字，比如 60 和 40。")
            return redirect("app:director-dashboard", pk=tournament.pk)
        law = law_template.law if law_template is not None else ""
        reason = custom_note or "裁判改分"

    reason = reason.strip()

    adjustment = (
        app.models.ScoreAdjustment.objects.filter(hand=hand).first()
        or app.models.ScoreAdjustment(hand=hand)
    )
    adjustment.ns_percent = ns_percent
    adjustment.ew_percent = ew_percent
    adjustment.reason = reason[:200]
    adjustment.law = law
    adjustment.actor = director

    try:
        adjustment.full_clean()
    except ValidationError as e:
        django_web_messages.error(request, f"改分没保存：{e.messages[0]}")
        return redirect("app:director-dashboard", pk=tournament.pk)

    adjustment.save()
    app.models.record_director_action(
        actor=director,
        kind=app.models.DirectorAction.KIND_ADJUST,
        tournament=tournament,
        hand=hand,
        detail=(
            f"南北 {ns_percent:g}% / 东西 {ew_percent:g}%"
            + (f"（{law}）" if law else "")
            + f"：{reason}"
        ),
    )
    django_web_messages.success(request, "改分已保存，成绩表会按新分数重算。")
    return redirect("app:director-dashboard", pk=tournament.pk)
