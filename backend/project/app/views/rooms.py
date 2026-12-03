"""私人房间：几个人凑齐两对，点一下就开始，不用等报名截止。

房间就是一个 `is_private=True` 的 `Tournament`，靠邀请码找到。它和公开比赛
共用同一套发牌、叫牌、打牌、计分逻辑；区别只在入口和开赛方式：

* 不出现在大厅的公开比赛列表里，也不会被“新建比赛”捡走；
* 报名截止时间设在一年后，所以时钟不会替它开赛（也就不会塞满机器人）；
* `room_start_view` 在四个人（两对）到齐后手动设置截止时间并开赛。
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

import app.models
import app.models.tournament
from app.views import Forbid
from app.views.misc import AuthedHttpRequest, logged_in_as_player_required

logger = logging.getLogger(__name__)

ROOM_CAPACITY_PAIRS = 2


def _pairs_for(tournament: app.models.Tournament) -> list[dict[str, app.models.Player]]:
    """The pairs signed up for `tournament`, each pair listed once.

    `TournamentSignup` has one row per player; a pair therefore shows up twice.
    """
    signups = (
        app.models.TournamentSignup.objects.filter(tournament=tournament)
        .select_related("player__user", "player__partner__user")
        .order_by("player__user__username")
    )
    seen: set[int] = set()
    pairs: list[dict[str, app.models.Player]] = []
    for signup in signups:
        player = signup.player
        if player.pk in seen or player.partner is None:
            continue
        partner = player.partner
        seen.update({player.pk, partner.pk})
        pairs.append({"player": player, "partner": partner})
    return pairs


def _is_in_room(tournament: app.models.Tournament, player: app.models.Player | None) -> bool:
    if player is None:
        return False
    pks = [player.pk]
    if player.partner_id is not None:
        pks.append(player.partner_id)
    return app.models.TournamentSignup.objects.filter(
        tournament=tournament, player_id__in=pks
    ).exists()


def _ensure_partner(player: app.models.Player) -> None:
    """A room needs pairs, so give a lone player a computer partner."""
    if player.partner is None:
        player.create_synthetic_partner()


def _members_of(tournament: app.models.Tournament) -> list[app.models.Player]:
    """Everybody who was in this room, whether or not play has started.

    Before play starts that is the signup table. After it starts the signups are
    still there until the tournament completes, and once it completes they are
    deleted -- but the hands remain, and they name all four seats.
    """
    seen: dict[int, app.models.Player] = {}
    for hand in tournament.hands().select_related(
        "North", "East", "South", "West"
    ):
        for attribute in app.models.common.attribute_names:
            player = getattr(hand, attribute)
            seen[player.pk] = player
    if seen:
        return list(seen.values())

    for signup in app.models.TournamentSignup.objects.filter(
        tournament=tournament
    ).select_related("player__partner"):
        player = signup.player
        seen[player.pk] = player
        if player.partner is not None:
            seen[player.partner.pk] = player.partner
    return list(seen.values())


def _pairs_from(members: list[app.models.Player]) -> list[tuple]:
    """Group members into partnerships, each pair returned once."""
    seen: set[int] = set()
    pairs: list[tuple] = []
    for player in sorted(members, key=lambda p: p.pk):
        if player.pk in seen or player.partner_id is None:
            continue
        partner = player.partner
        seen.update({player.pk, partner.pk})
        pairs.append((player, partner))
    return pairs


def _room_by_code(code: str) -> app.models.Tournament:
    return get_object_or_404(
        app.models.Tournament, join_code=code.strip().upper(), is_private=True
    )


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_create_view(request: AuthedHttpRequest) -> HttpResponse:
    player = request.user.player
    assert player is not None

    if player.currently_seated:
        django_web_messages.warning(request, "你正在一局牌里，打完或退出后再开房间。")
        return HttpResponseRedirect(reverse("app:lobby"))

    try:
        _ensure_partner(player)
        tournament = app.models.Tournament.objects.create_private_room()
        tournament.sign_up_player_and_partner(player)
    except (app.models.tournament.TournamentSignupError, app.models.PartnerException) as e:
        django_web_messages.error(request, f"开房间失败：{e}")
        return HttpResponseRedirect(reverse("app:lobby"))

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

    if tournament.signup_deadline_has_passed() or tournament.hands().exists():
        django_web_messages.warning(request, f"房间 {code} 已经开赛了。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    pairs = _pairs_for(tournament)
    if len(pairs) >= ROOM_CAPACITY_PAIRS and not _is_in_room(tournament, player):
        django_web_messages.warning(request, f"房间 {code} 已经坐满两对了。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    try:
        _ensure_partner(player)
        tournament.sign_up_player_and_partner(player)
    except (app.models.tournament.TournamentSignupError, app.models.PartnerException) as e:
        django_web_messages.error(request, f"加入房间失败：{e}")
        return HttpResponseRedirect(reverse("app:lobby"))

    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))


def _redirect_for(tournament: app.models.Tournament, viewer) -> str | None:
    """Where this viewer should be instead of the room page, if anywhere."""
    if (
        viewer is not None
        and viewer.current_hand is not None
        and viewer.current_hand.board.tournament_id == tournament.pk
    ):
        return reverse("app:hand-dispatch", kwargs={"pk": viewer.current_hand.pk})

    return None


def _room_state_token(*, tournament: app.models.Tournament, pairs, viewer) -> str:
    """A cheap fingerprint of everything the room page shows.

    The page polls `/room/<code>/state/` and reloads when this changes, so it must
    include every fact the page renders: who is in which pair, whether play has
    started (and whose hand we'd land on), and whether a director paused us.
    """
    parts = [
        ",".join(str(pair["player"].pk) for pair in pairs),
        f"started={int(bool(tournament.hands().exists()))}",
        f"deadline_passed={int(tournament.signup_deadline_has_passed())}",
        f"paused={int(tournament.is_paused)}",
        f"complete={int(tournament.is_complete)}",
        f"hands={tournament.hands().count()}",
        f"viewer_hand={getattr(viewer, 'current_hand_id', None) or ''}",
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def room_state_view(request, code: str) -> JsonResponse:
    """What the room page polls so it doesn't need a manual refresh."""
    tournament = _room_by_code(code)
    viewer: app.models.Player | None = getattr(request.user, "player", None)

    return JsonResponse(
        {
            "state": _room_state_token(
                tournament=tournament, pairs=_pairs_for(tournament), viewer=viewer
            ),
            "redirect": _redirect_for(tournament, viewer),
        }
    )


def room_view(request, code: str) -> HttpResponse:
    tournament = _room_by_code(code)

    viewer: app.models.Player | None = getattr(request.user, "player", None)

    if (redirect_url := _redirect_for(tournament, viewer)) is not None:
        return HttpResponseRedirect(redirect_url)

    pairs = _pairs_for(tournament)
    humans = sum(1 for pair in pairs for p in pair.values() if not p.synthetic)
    is_started = tournament.signup_deadline_has_passed() or tournament.hands().exists()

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

    context = {
        "code": tournament.join_code,
        "tournament": tournament,
        "pairs": pairs,
        # Padding the pairs out to capacity lets the template show the empty seats
        # without doing arithmetic in the template language.
        "pair_slots": pairs + [None] * max(0, ROOM_CAPACITY_PAIRS - len(pairs)),
        "viewer_pair_index": next(
            (
                i
                for i, pair in enumerate(pairs)
                if viewer is not None and viewer in (pair["player"], pair["partner"])
            ),
            None,
        ),
        "total_players": 2 * len(pairs),
        "humans": humans,
        "capacity": ROOM_CAPACITY_PAIRS,
        "is_started": is_started,
        "is_paused": tournament.is_paused,
        "hands": hands,
        "can_start": (
            not is_started
            and _is_in_room(tournament, viewer)
            and len(pairs) >= ROOM_CAPACITY_PAIRS
        ),
        "missing_pairs": max(0, ROOM_CAPACITY_PAIRS - len(pairs)),
        "invite_url": request.build_absolute_uri(
            reverse("app:room", kwargs={"code": tournament.join_code})
        ),
        "state_url": reverse("app:room-state", kwargs={"code": tournament.join_code}),
        "state_token": _room_state_token(
            tournament=tournament, pairs=pairs, viewer=viewer
        ),
        "is_complete": tournament.is_complete,
        "members": members,
        "can_play_again": can_play_again,
        "tournament_url": reverse("app:tournament", kwargs={"pk": tournament.pk}),
    }
    return TemplateResponse(request, "room.html", context=context)


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_start_view(request: AuthedHttpRequest, code: str) -> HttpResponse:
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    if not _is_in_room(tournament, player):
        return Forbid("只有房间里的牌手才能开赛。")

    if tournament.is_complete or tournament.hands().exists():
        django_web_messages.info(request, "这个房间已经开赛了。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    pairs = _pairs_for(tournament)
    if len(pairs) < ROOM_CAPACITY_PAIRS:
        django_web_messages.warning(
            request, f"还差 {ROOM_CAPACITY_PAIRS - len(pairs)} 对牌手，等同事进来再开赛。"
        )
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    tournament.signup_deadline = timezone.now()
    tournament.save()
    app.models.tournament._do_signup_expired_stuff(tournament)

    player.refresh_from_db()
    if player.current_hand is not None:
        return HttpResponseRedirect(
            reverse("app:hand-dispatch", kwargs={"pk": player.current_hand.pk})
        )
    return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))


@require_http_methods(["POST"])
@logged_in_as_player_required()
def room_again_view(request: AuthedHttpRequest, code: str) -> HttpResponse:
    """打完一局，用同一批人、同一个房间号再来一局。

    The finished tournament gives up its code (completed tournaments don't need
    one), and a fresh private tournament takes it, so everybody's bookmark and
    the invite link keep working.
    """
    tournament = _room_by_code(code)
    player = request.user.player
    assert player is not None

    members = _members_of(tournament)
    if player.pk not in {member.pk for member in members}:
        return Forbid("只有这个房间里的人才能再来一局。")

    if not tournament.is_complete:
        django_web_messages.info(request, "这一局还没结束，不用重开。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    pairs = _pairs_from(members)
    if not pairs:
        django_web_messages.error(request, "找不到上一局的人，没法再来一局。")
        return HttpResponseRedirect(reverse("app:room", kwargs={"code": code}))

    try:
        with transaction.atomic():
            tournament.join_code = None
            tournament.save(update_fields=["join_code"])
            new_room = app.models.Tournament.objects.create_private_room(
                join_code=code
            )
            for a, b in pairs[:ROOM_CAPACITY_PAIRS]:
                if a.partner_id != b.pk:
                    a.partner_with(b)
                new_room.sign_up_player_and_partner(a)
    except (
        app.models.tournament.TournamentSignupError,
        app.models.PartnerException,
    ) as e:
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

    pks = [player.pk]
    if player.partner_id is not None:
        pks.append(player.partner_id)
    app.models.TournamentSignup.objects.filter(
        tournament=tournament, player_id__in=pks
    ).delete()

    django_web_messages.info(request, f"你离开了房间 {code}。")
    return HttpResponseRedirect(reverse("app:lobby"))
