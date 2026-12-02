import logging

from django.contrib import messages as django_web_messages
from django.contrib.auth.decorators import login_required
from django.http import (
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseNotFound,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import escape, format_html
from django.views.decorators.http import require_http_methods

from app.forms import SignupForm

logger = logging.getLogger(__name__)


def home_view(request):
    if hasattr(request.user, "player"):
        return HttpResponseRedirect(reverse("app:player", kwargs={"pk": request.user.player.pk}))
    return render(request, "home.html")


# TODO -- investigate https://docs.allauth.org/en/latest/mfa/introduction.html as a better way of signing up and
# authenticating
def signup_view(request):
    def start_over_with_message(message):
        django_web_messages.add_message(
            request,
            django_web_messages.INFO,
            message,
        )
        context["form"] = SignupForm()
        return TemplateResponse(request, "signup.html", context=context)

    context = {}

    if request.method == "GET":
        context["form"] = SignupForm()
        return TemplateResponse(request, "signup.html", context=context)

    if request.method == "POST":
        form = SignupForm(request.POST)
        if not form.is_valid():
            # TODO -- isn't there some fancy way to tart up the form with the errors?
            return start_over_with_message(f"Something's rotten in the state of {form.errors=}")

        # TODO: if it's a UNIQUE constraint failure, change the user's password
        try:
            form.create_user()
        except Exception as e:
            return start_over_with_message(str(e))

        return HttpResponseRedirect(reverse("login"))
    return None


def Forbid(e: Exception | str, content_type: str = "text/html") -> HttpResponseForbidden:
    logger.warning("%s", f"{e=}")
    if content_type == "text/html":
        tarted_up_html = format_html("<body>{}</body>", escape(e))
        return HttpResponseForbidden(tarted_up_html)

    # probably application/json but let's not be fussy
    return HttpResponseForbidden(str(e), content_type=content_type)


def NotFound(e: Exception | str) -> HttpResponseNotFound:
    return HttpResponseNotFound(escape(e))


# https://developers.google.com/search/docs/crawling-indexing/robots/intro
def robots_dot_txt(request):
    return HttpResponse(
        "User-agent: *\nDisallow: /\n",
        headers={"Content-Type": "text/plain"},
        status=200,
    )


def guide_view(request):
    """A plain-language, all-Chinese "how to play / how to use this site" page."""
    return render(request, "guide.html")


@require_http_methods(["GET", "POST"])
@login_required
def practice_view(request):
    """开一桌练习：你 + 三个电脑，打一副，不计成绩。"""
    import app.practice  # imported late: it pulls in the bot machinery

    player = getattr(request.user, "player", None)
    if player is None:
        django_web_messages.error(
            request,
            "这个账号没有牌手身份（管理员账号不能上桌）。请先用「注册」建一个牌手账号。",
        )
        return HttpResponseRedirect(reverse("app:home"))

    difficulty = request.POST.get("difficulty") or request.GET.get("difficulty") or "easy"

    try:
        hand = app.practice.create_practice_hand(player, difficulty=difficulty)
    except app.practice.PracticeUnavailable as busy:
        django_web_messages.warning(
            request,
            f"你正在另一局里（{busy.hand}），先打完或者退出那局，再来练习。",
        )
        return HttpResponseRedirect(
            reverse("app:hand-dispatch", kwargs={"pk": busy.hand.pk})
        )
    except Exception as e:  # 座位冲突之类的，别把 500 甩给用户
        django_web_messages.error(request, f"开练习桌失败：{e}")
        return HttpResponseRedirect(reverse("app:home"))

    app.practice.advance_bots(hand)
    return HttpResponseRedirect(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))
