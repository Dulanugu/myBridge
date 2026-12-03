from __future__ import annotations

from django.contrib import admin
from django.db import models


class LessonProgress(models.Model):
    """一个牌手在某节课上的成绩。课程正文本身在 `app/teaching.py` 里。"""

    player = models.ForeignKey(
        "Player",
        on_delete=models.CASCADE,
        related_name="lesson_progress",
    )
    lesson_slug = models.CharField(max_length=64)
    best_score = models.PositiveSmallIntegerField(default=0, db_comment="Percent, 0–100")
    attempts = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                name="%(app_label)s_%(class)s_one_per_player_per_lesson",
                fields=["player", "lesson_slug"],
            ),
        ]

    def __repr__(self) -> str:
        return f"<LessonProgress {self.lesson_slug} {self.best_score}%>"


@admin.register(LessonProgress)
class LessonProgressAdmin(admin.ModelAdmin):
    list_display = ["player", "lesson_slug", "best_score", "attempts", "completed_at"]
