"""教学：课程列表、正文、小测验与完成记录。"""

from __future__ import annotations

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse

import app.teaching
from app.models import LessonProgress, Player


def _human_player(name: str = "learner") -> Player:
    user = auth_models.User.objects.create_user(name)
    return Player.objects.create(user=user)


def _client_for(player: Player) -> Client:
    c = Client()
    c.force_login(player.user)
    return c


def _lesson_url(slug: str) -> str:
    return reverse("app:lesson", kwargs={"slug": slug})


@pytest.mark.django_db
def test_the_lesson_list_renders_for_anonymous_visitors() -> None:
    response = Client().get(reverse("app:learn"))
    assert response.status_code == 200
    html = response.content.decode()
    for lesson in app.teaching.LESSONS:
        assert lesson.title in html


@pytest.mark.django_db
def test_a_lesson_renders_its_body_and_quiz() -> None:
    lesson = app.teaching.LESSONS[0]
    response = Client().get(_lesson_url(lesson.slug))
    assert response.status_code == 200
    html = response.content.decode()
    assert lesson.title in html
    assert "每墩四个人各出一张" in html
    assert "小测验" in html


@pytest.mark.django_db
def test_an_unknown_lesson_is_a_404() -> None:
    assert Client().get(_lesson_url("nope")).status_code == 404


@pytest.mark.django_db
def test_anonymous_quiz_submission_is_refused() -> None:
    lesson = app.teaching.LESSONS[0]
    response = Client().post(_lesson_url(lesson.slug), {"q0": "1", "q1": "2"})
    assert response.status_code == 403
    assert not LessonProgress.objects.exists()


@pytest.mark.django_db
def test_a_perfect_quiz_is_recorded() -> None:
    player = _human_player()
    lesson = app.teaching.LESSONS[0]

    response = _client_for(player).post(_lesson_url(lesson.slug), {"q0": "1", "q1": "2"})

    assert response.status_code == 200
    assert "答对了" in response.content.decode()

    progress = LessonProgress.objects.get(player=player, lesson_slug=lesson.slug)
    assert progress.best_score == 100
    assert progress.attempts == 1
    assert progress.completed_at is not None


@pytest.mark.django_db
def test_a_worse_retry_does_not_lower_the_best_score() -> None:
    player = _human_player()
    lesson = app.teaching.LESSONS[0]
    c = _client_for(player)

    c.post(_lesson_url(lesson.slug), {"q0": "1", "q1": "2"})
    c.post(_lesson_url(lesson.slug), {"q0": "0", "q1": "0"})

    progress = LessonProgress.objects.get(player=player, lesson_slug=lesson.slug)
    assert progress.best_score == 100
    assert progress.attempts == 2


@pytest.mark.django_db
def test_a_better_retry_raises_the_best_score() -> None:
    player = _human_player()
    lesson = app.teaching.LESSONS[0]
    c = _client_for(player)

    c.post(_lesson_url(lesson.slug), {"q0": "0", "q1": "0"})
    assert LessonProgress.objects.get(player=player).best_score == 0

    c.post(_lesson_url(lesson.slug), {"q0": "1", "q1": "2"})
    assert LessonProgress.objects.get(player=player).best_score == 100


@pytest.mark.django_db
def test_completed_lessons_show_on_the_list() -> None:
    player = _human_player()
    lesson = app.teaching.LESSONS[0]
    _client_for(player).post(_lesson_url(lesson.slug), {"q0": "1", "q1": "2"})

    html = _client_for(player).get(reverse("app:learn")).content.decode()
    assert "最好 100 分" in html
    assert "已完成 1 / 4" in html
