"""教学中心：课程列表、正文、小测验与完成记录。"""

from __future__ import annotations

import logging

from django.http import Http404, HttpResponse
from django.template.response import TemplateResponse
from django.utils import timezone

import app.models
import app.teaching
from app.views import Forbid

logger = logging.getLogger(__name__)


def lesson_list_view(request) -> HttpResponse:
    player: app.models.Player | None = getattr(request.user, "player", None)
    progress_by_slug: dict[str, app.models.LessonProgress] = {}
    if player is not None:
        progress_by_slug = {
            progress.lesson_slug: progress
            for progress in app.models.LessonProgress.objects.filter(player=player)
        }

    items = [
        {"lesson": lesson, "progress": progress_by_slug.get(lesson.slug)}
        for lesson in app.teaching.LESSONS
    ]
    context = {
        "items": items,
        "done": sum(1 for item in items if item["progress"] is not None),
        "total": len(items),
        "has_player": player is not None,
    }
    return TemplateResponse(request=request, template="learn_list.html", context=context)


def lesson_detail_view(request, slug: str) -> HttpResponse:
    lesson = app.teaching.lesson_by_slug(slug)
    if lesson is None:
        raise Http404(f"没有这节课：{slug}")

    player: app.models.Player | None = getattr(request.user, "player", None)
    progress = (
        app.models.LessonProgress.objects.filter(player=player, lesson_slug=slug).first()
        if player is not None
        else None
    )

    result: app.teaching.QuizResult | None = None
    if request.method == "POST":
        if player is None:
            return Forbid("先登录并注册牌手账号，才能记成绩。")

        answers: dict[int, int | None] = {}
        for index in range(len(lesson.questions)):
            raw = request.POST.get(f"q{index}")
            answers[index] = int(raw) if raw is not None and raw.isdigit() else None

        result = app.teaching.grade(lesson, answers)

        if progress is None:
            progress = app.models.LessonProgress(player=player, lesson_slug=slug)
        progress.attempts += 1
        progress.best_score = max(progress.best_score, result.percent)
        if progress.completed_at is None:
            progress.completed_at = timezone.now()
        progress.save()

    context = {
        "lesson": lesson,
        "progress": progress,
        "result": result,
        "next_lesson": app.teaching.next_lesson(slug),
    }
    return TemplateResponse(request=request, template="learn_lesson.html", context=context)
