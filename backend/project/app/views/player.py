from __future__ import annotations

import datetime
import json
import logging
from typing import Any, cast

import django_tables2 as tables
from django.contrib import messages as django_web_messages
from django.db.models import F, Q
from django.db.models.query import QuerySet
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseNotAllowed,
    HttpResponseNotFound,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.templatetags.l10n import localize
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import SafeString, mark_safe
from django.views.decorators.http import require_http_methods
from django_filters import FilterSet
from django_filters.views import FilterView

import app.readers
import app.rendering
import app.stats
import app.zh
from app.models import PartnerException, PartnershipInvite, Player, TournamentSignup
from app.models.player import JOIN, SPLIT
from app.models.types import PK
from app.templatetags.player_extras import sedate_link

from . import Forbid
from .misc import (
    AuthedHttpRequest,
    logged_in_as_player_required,
    make_tournament_filter_dropdown_list_items,
)

logger = logging.getLogger(__name__)


def player_detail_endpoint(*, player_pk: PK) -> str:
    return reverse("app:player", args=[player_pk])


def partnership_status_channel_name(*, viewer, subject) -> str:
    return f"partnership-status:{viewer.pk=}:{subject.pk=}"


def _splitsville_warning(viewer: Player) -> str:
    """What breaking up is about to cost, in a sentence; empty if it costs nothing.

    Splitting up mid-tournament is not just leaving the table you're at: the movement
    had you down for every later round too, and you don't get those boards back.  Say
    so before they click, rather than explaining it afterwards in the standings.
    """
    if (hand := viewer.current_hand) is not None and not hand.tournament.is_complete:
        return (
            f"拆伙等于退出第{hand.tournament.display_number}场，两个人一起退。"
            " 没打的牌按 40% 计分，本该和你们对上的那对按 60% 计分。"
            " 而且这场比赛你们不能再进来了。确定要拆吗？"
        )

    if (signup := TournamentSignup.objects.filter(player=viewer).first()) is not None:
        return (
            f"你和搭档已经报名第{signup.tournament.display_number}场；"
            " 拆伙会让你们俩都退出这场。确定吗？"
        )

    return ""


def _splitsville_context(
    *, request: AuthedHttpRequest, player_pk: PK, viewer: Player
) -> dict[str, Any]:
    return {
        "button_content": "拆伙",
        "button_submit_value": SPLIT,
        "confirm": _splitsville_warning(viewer),
        "form_action": player_detail_endpoint(player_pk=player_pk),
        "input_hidden_value": request.get_full_path(),
    }


def _partnerup_context(*, request: AuthedHttpRequest, subject_pk: PK) -> dict[str, Any]:
    return {
        "button_content": "邀请搭档",
        "button_submit_value": JOIN,
        # Nothing to warn about, but the key has to be here: FASTDEV_STRICT_IF makes
        # `{% if action_button.confirm %}` an error rather than a silent False when the
        # key is missing, so every button context needs the same shape.
        "confirm": "",
        "form_action": player_detail_endpoint(player_pk=subject_pk),
        "input_hidden_value": reverse("app:tournament-list") + "?open_for_signups=True",
    }


def _find_a_partner_link():
    return format_html(
        '<a class="btn btn-sm btn-primary" href="{}?has_partner=False&exclude_me=True">找个搭档</a>',
        reverse("app:players"),
    )


def _describe_partnership(*, subject: Player, as_viewed_by: Player) -> str:
    if subject.partner is None:
        if subject == as_viewed_by:
            return _find_a_partner_link()

        return f"{subject.name} 还没有搭档 😢"

    possessive_noun = format_html("{}的", app.rendering.player_link(subject))
    if subject == as_viewed_by:
        possessive_noun = SafeString("你的")

    if subject.partner == as_viewed_by:
        text = format_html("{}搭档就是你！", possessive_noun)
    else:
        text = format_html(
            "{}搭档是 {}", possessive_noun, app.rendering.player_link(subject.partner)
        )

    return format_html("{}", text)


def _get_partner_action_from_context(
    *, request: AuthedHttpRequest, subject: Player, as_viewed_by: Player | None
) -> dict[str, Any] | None:
    """
    Each player has (for our purposes) a few possible states:

    * no partner, unseated
    * partner, unseated
    * partner, seated

    If viewer == subject, the outcome is "splitsville" if viewer has a partner; otherwise nuttin'.  Otherwise ...

    | viewer state      | subject state     | outcome                                                        |
    |-------------------+-------------------+----------------------------------------------------------------|
    | no partner        | no partner        | partnerup                                                      |
    | no partner        | partner, unseated | --                                                             |
    | no partner        | seated            | --                                                             |
    | partner, unseated | no partner        | --                                                             |
    | partner, unseated | partner, unseated | splitsville, if we are each other's partner; otherwise tableup |
    | partner, unseated | seated            | --                                                             |
    | seated            | no partner        | --                                                             |
    | seated            | partner, unseated | --                                                             |
    | seated            | seated            | splitsville, if we are each other's partner; otherwise nothing |
    """

    if as_viewed_by is None:
        return None

    if as_viewed_by == subject:
        if subject.partner is not None:
            return _splitsville_context(request=request, player_pk=subject.pk, viewer=as_viewed_by)

        return None

    if subject.partner == as_viewed_by:
        return _splitsville_context(request=request, player_pk=subject.pk, viewer=as_viewed_by)

    if {subject.partner, as_viewed_by.partner} == {None}:
        return _partnerup_context(request=request, subject_pk=subject.pk)

    if as_viewed_by.partner is None:
        return None

    if {subject.currently_seated, as_viewed_by.currently_seated} == {
        False
    } and not subject.currently_seated:
        if subject.partner == as_viewed_by:
            return _splitsville_context(request=request, player_pk=subject.pk, viewer=as_viewed_by)

    return None


def _partnership_context(
    *, request: AuthedHttpRequest, subject: Player, as_viewed_by: Player
) -> dict[str, Any]:
    context = {
        "as_viewed_by": as_viewed_by,
        "partnership_event_source_endpoint": f"/events/player/{partnership_status_channel_name(viewer=as_viewed_by, subject=subject)}",
        "subject": subject,
        "text": _describe_partnership(subject=subject, as_viewed_by=as_viewed_by),
    }
    if (
        form_stuff := _get_partner_action_from_context(
            request=request, subject=subject, as_viewed_by=as_viewed_by
        )
    ) is not None:
        context["button_context"] = form_stuff

    return context


@logged_in_as_player_required()
def player_stats_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """个人统计页：副数、场次、逐场比赛分。"""
    player: Player = get_object_or_404(Player, pk=pk)
    return TemplateResponse(
        request=request,
        template="player_stats.html",
        context={"player": player, "stats": app.stats.stats_for(player)},
    )


@require_http_methods(["GET", "POST"])
@logged_in_as_player_required()
def player_detail_view(request: AuthedHttpRequest, pk: PK | None = None) -> HttpResponse:
    assert request.user.player is not None
    who_clicked = request.user.player  # aka "as_viewed_by"
    redirect_to_hand = False

    if pk is None:
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])

        pk = request.user.player.pk
        redirect_to_hand = True

    subject: Player = get_object_or_404(Player, pk=pk)

    if redirect_to_hand and subject.currently_seated:
        current_hand = subject.current_hand
        assert current_hand is not None
        return HttpResponseRedirect(reverse("app:hand-dispatch", kwargs={"pk": current_hand.pk}))

    common_context = {
        "player": subject,
    }

    if request.method == "POST":
        action = request.POST.get("action")

        try:
            if action == SPLIT:
                who_clicked.break_partnership()
            elif action == JOIN:
                if subject.pk == who_clicked.pk:
                    raise PartnerException("不能邀请自己当搭档。")
                if subject.synthetic:
                    # Bots have nobody to ask.
                    who_clicked.partner_with(subject)
                    django_web_messages.success(
                        request, f"你和电脑「{subject.name}」现在是搭档了。"
                    )
                else:
                    if subject.is_director:
                        raise PartnerException("裁判不参赛，不能当搭档。")
                    PartnershipInvite.objects.get_or_create(
                        from_player=who_clicked, to_player=subject
                    )
                    django_web_messages.info(
                        request,
                        f"已向 {subject.name} 发出搭档邀请，等对方接受后才会生效。",
                    )
            else:
                return HttpResponseBadRequest(
                    escape(f"{action=} but I only accept {SPLIT=} or {JOIN=}")
                )

        except PartnerException as e:
            django_web_messages.add_message(
                request,
                django_web_messages.INFO,
                str(e),
                fail_silently=True,
            )
            return Forbid(e)

        next_ = request.POST.get("next") or request.get_full_path()
        if not url_has_allowed_host_and_scheme(
            next_, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            next_ = request.get_full_path()
        return HttpResponseRedirect(next_)

    return TemplateResponse(
        request,
        "player_detail.html",
        context=common_context
        | _partnership_context(request=request, subject=subject, as_viewed_by=who_clicked)
        | {
            "invites": PartnershipInvite.objects.filter(to_player=who_clicked).select_related(
                "from_player"
            ),
        },
    )

def _bot_checkbox_view_context(request: AuthedHttpRequest, pk: PK) -> dict[str, Any]:
    player: Player = get_object_or_404(Player, pk=pk)

    context = {"error_message": ""}

    try:
        player.toggle_bot()
    except Exception as e:
        context["error_message"] = str(e)
    else:
        assert request.user.player is not None
        request.user.player.refresh_from_db(fields=["allow_bot_to_play_for_me"])

    return context


@require_http_methods(["POST"])
@logged_in_as_player_required(redirect=False)
def bot_checkbox_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    viewer = request.user.player
    assert viewer is not None
    if viewer.pk != pk:
        # The checkbox is "let the computer play *my* cards".  Turning it on for
        # somebody else's seat would take their hand away from them.
        return Forbid("只能切换自己的电脑代打。")
    context = _bot_checkbox_view_context(request, pk)
    return TemplateResponse(request, "bot-checkbox.html", context=context)


def by_name_or_pk_view(_request: HttpRequest, name_or_pk: str) -> HttpResponse:
    payload = app.readers.get_player_summary_by_name_or_pk(name_or_pk)

    if payload is None:
        logger.debug(f"Nuttin' from pk={name_or_pk=}")
        return HttpResponseNotFound()

    return HttpResponse(json.dumps(payload), headers={"Content-Type": "text/json"})


@require_http_methods(["POST"])
@logged_in_as_player_required()
def partnership_invite_respond_view(request: AuthedHttpRequest, pk: PK) -> HttpResponse:
    """Accept or decline a partnership invitation addressed to you."""
    invite: PartnershipInvite = get_object_or_404(PartnershipInvite, pk=pk)
    viewer = request.user.player
    assert viewer is not None
    if invite.to_player_id != viewer.pk:
        return Forbid("这个邀请不是发给你的。")

    action = request.POST.get("action")
    if action == "accept":
        try:
            invite.from_player.partner_with(viewer)
        except PartnerException as e:
            django_web_messages.warning(request, f"没法接受：{e}")
        else:
            # Any other pending invitation involving either of us is moot now.
            PartnershipInvite.objects.filter(
                Q(from_player__in=(invite.from_player, viewer))
                | Q(to_player__in=(invite.from_player, viewer))
            ).delete()
            django_web_messages.success(request, f"你和 {invite.from_player.name} 现在是搭档了。")
            return HttpResponseRedirect(reverse("app:player"))
    elif action == "decline":
        django_web_messages.info(request, f"你拒绝了 {invite.from_player.name} 的邀请。")
    else:
        return HttpResponseBadRequest("不认识这个操作。")

    invite.delete()
    return HttpResponseRedirect(reverse("app:player"))


@require_http_methods(["POST"])
@logged_in_as_player_required(redirect=False)
def player_create_synthetic_partner_view(request: AuthedHttpRequest) -> HttpResponse:
    assert request.user.player is not None
    next_ = request.POST.get("next") or request.get_full_path()
    try:
        partner = request.user.player.create_synthetic_partner()
    except Exception as e:
        return HttpResponseBadRequest(str(e))

    django_web_messages.add_message(
        request,
        django_web_messages.INFO,
        mark_safe(_describe_partnership(subject=partner, as_viewed_by=request.user.player)),
    )
    if not url_has_allowed_host_and_scheme(
        next_, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_ = request.get_full_path()
    return HttpResponseRedirect(next_)


def _row_style(record: Player) -> str:
    """Faintly tint a row by how recently that player did something.

    It used to be a dotted box plus white/lightgrey/darkgrey backgrounds, which
    fought the rest of the page. A barely-there wash says the same thing without
    drawing a box around every row.
    """
    def tint():
        when = datetime.datetime.min.replace(tzinfo=datetime.UTC)

        if record.last_action is not None:
            when = datetime.datetime.fromisoformat(record.last_action[0])

        now = timezone.now()

        if now - when < datetime.timedelta(seconds=3600):
            return "rgba(0, 0, 0, 0)"

        if now - when < datetime.timedelta(seconds=3600 * 24):
            return "rgba(0, 0, 0, .022)"

        return "rgba(0, 0, 0, .045)"

    return format_html(
        "--bs-table-bg: {}",
        tint(),
    )


class PlayerTable(tables.Table):
    who = tables.Column(accessor=tables.A("user__username"), verbose_name="牌手")
    partner = tables.Column(verbose_name="同伴")
    where = tables.Column(empty_values=(), order_by=["current_hand"], verbose_name="位置")
    tournament = tables.Column(
        empty_values=(), order_by=["tournamentsignup"], verbose_name="比赛"
    )
    last_activity = tables.Column(
        accessor=tables.A("last_action"), empty_values=(), verbose_name="最后活动"
    )
    action = tables.Column(empty_values=(), orderable=False, verbose_name="操作")

    def order_last_activity(self, queryset, is_descending):
        f_clause = F("last_action")
        if is_descending:
            f_clause = f_clause.desc(nulls_last=True)
        else:
            f_clause = f_clause.asc(nulls_first=True)

        return (queryset.order_by(f_clause), True)

    def render_action(self, record) -> SafeString:
        as_viewed_by = getattr(self.request.user, "player", None)
        if as_viewed_by is None:
            return SafeString("")

        return render_to_string(
            "player_action.html",
            request=self.request,
            context={
                "action_button": _get_partner_action_from_context(
                    request=cast(AuthedHttpRequest, self.request),
                    subject=record,
                    as_viewed_by=as_viewed_by,
                ),
            },
        )

    def render_last_activity(self, value) -> SafeString:
        from django.utils import timezone

        if value is None:
            return SafeString("")

        when = timezone.localtime(datetime.datetime.fromisoformat(value[0]))
        what = app.zh.action_text(value[1])
        return format_html("{} {}: {}", localize(when), when.tzname(), what)

    def render_partner(self, record) -> SafeString:
        return sedate_link(record.partner, self.request.user)

    def render_tournament(self, record) -> SafeString:
        if (ts := getattr(record, "tournamentsignup", None)) is not None:
            t = ts.tournament
            return format_html(
                """ <a href="{}"> {} </a> """,
                reverse("app:tournament", kwargs=dict(pk=t.pk)),
                t,
            )
        elif record.current_hand is not None:
            t = record.current_hand.board.tournament
            return format_html(
                """ <a href="{}"> {} </a> """,
                reverse("app:tournament", kwargs=dict(pk=t.pk)),
                t,
            )
        return SafeString("")

    def render_where(self, record) -> SafeString:
        hand = record.current_hand
        if hand:
            return format_html(
                """ <a href="{}">牌桌 {}</a> """,
                reverse("app:hand-dispatch", kwargs=dict(pk=hand.pk)),
                hand.table_display_number,
            )
        else:
            return format_html("""<a href="{}">大厅</a>""", reverse("app:lobby"))

    def render_who(self, record) -> SafeString:
        return sedate_link(record, self.request.user)

    class Meta:
        row_attrs = {"style": _row_style}


class PlayerFilter(FilterSet):
    class Meta:
        model = Player
        # TODO -- allow filtering on the components of last_action
        exclude = ["last_action", "random_state"]


def _players_for_tournament(tournament_display_number: int | str) -> Q:
    current_hand = Q(current_hand__board__tournament__display_number=tournament_display_number)
    signup = Q(tournamentsignup__tournament__display_number=tournament_display_number)
    return current_hand | signup


class PlayerListView(tables.SingleTableMixin, FilterView):
    model = Player
    table_class = PlayerTable
    template_name = "player_list.html"

    filterset_class = PlayerFilter
    table_pagination = {"per_page": 15}

    has_partner: bool | None

    def get_queryset(self) -> QuerySet:
        qs = self.model.objects.prepop().order_by(F("last_action").desc(nulls_last=True))

        if (seated := self.request.GET.get("seated")) is not None:
            qs = qs.filter(current_hand__isnull=(seated.lower() != "true"))

        if (hp := self.request.GET.get("has_partner")) is not None:
            self.has_partner = hp.lower() == "true"
            qs = qs.filter(partner__isnull=not self.has_partner)
        else:
            self.has_partner = None

        if (
            tournament_display_number := self.request.GET.get("tournament__display_number")
        ) is not None:
            qs = qs.filter(_players_for_tournament(tournament_display_number))

        if (exclude_me := self.request.GET.get("exclude_me")) is not None and (
            player := getattr(self.request.user, "player", None)
        ) is not None:
            if exclude_me.lower() == "true":
                qs = qs.exclude(pk=player.pk).exclude(partner=player)

        return qs

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["title"] = "牌手"

        if (
            self.request.user is not None
            and (player := getattr(self.request.user, "player", None)) is not None
            and player.partner is None
            and not self.has_partner
            and self.get_queryset().count() == 0
        ):
            context["create_synth_partner_button"] = SafeString(
                """<button class="btn btn-primary" type="submit">给我配一个电脑搭档</button>"""
            )
            context["create_synth_partner_next"] = (
                reverse("app:tournament-list") + "?open_for_signups=True"
            )

        context["dropdown_list_items"] = make_tournament_filter_dropdown_list_items(
            self.request, "tournament__display_number"
        )
        return context
