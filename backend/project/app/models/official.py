"""裁判工具：人工改分与操作日志。

规则第 12 条允许裁判在牌局没有结果时直接判分，也允许裁判纠正明显错误。
`ScoreAdjustment` 就是那一笔人工判分：一旦存在，这一副牌桌面上打出的结果
作废，改按判给双方的百分比计入名次。

`DirectorAction` 记录裁判做过的每一件会改变比赛的事。改分、暂停、恢复，以及
裁判打开某一副牌看四家手牌，都留一行；出了问题能查到是谁、什么时候做的。
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

if TYPE_CHECKING:
    from .hand import Hand
    from .player import Player
    from .tournament import Tournament


class ScoreAdjustment(models.Model):
    """A director's artificial score for one hand, replacing whatever was played."""

    hand = models.OneToOneField(
        "Hand",
        on_delete=models.CASCADE,
        related_name="score_adjustment",
        db_comment="The hand whose result this replaces",
    )

    ns_percent = models.FloatField(
        db_comment="Percentage of the board awarded to North/South, 0-100",
        default=60.0,
    )
    ew_percent = models.FloatField(
        db_comment="Percentage of the board awarded to East/West, 0-100",
        default=40.0,
    )

    reason = models.CharField(
        max_length=200,
        db_comment="Why the director adjusted this board; shown in the audit log",
    )

    law = models.CharField(
        max_length=32,
        blank=True,
        default="",
        db_comment="Rule cited for the adjustment, e.g. 12C2; empty when none was chosen",
    )

    actor = models.ForeignKey(
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="score_adjustments",
        db_comment="The director who made the adjustment",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["hand__board__display_number", "hand__table_display_number"]

    def clean(self) -> None:
        for name, value in (("ns_percent", self.ns_percent), ("ew_percent", self.ew_percent)):
            if not (0.0 <= value <= 100.0):
                raise ValidationError({name: "百分比必须在 0 到 100 之间。"})
        if abs((self.ns_percent + self.ew_percent) - 100.0) > 0.01:
            raise ValidationError("南北和东西的百分比加起来必须是 100。")

    @property
    def ns_fraction(self) -> float:
        return self.ns_percent / 100.0

    @property
    def ew_fraction(self) -> float:
        return self.ew_percent / 100.0

    def __str__(self) -> str:
        return f"{self.hand}: 南北 {self.ns_percent:g}% / 东西 {self.ew_percent:g}%"


class DirectorAction(models.Model):
    """One thing a director did, kept so that a disputed result can be explained."""

    KIND_PAUSE = "pause"
    KIND_RESUME = "resume"
    KIND_ADJUST = "adjust"
    KIND_CLEAR_ADJUSTMENT = "clear_adjustment"
    KIND_VIEW_HAND = "view_hand"
    KIND_IMPORT_PBN = "import_pbn"
    KIND_KIBITZ_DELAY = "kibitz_delay"
    KIND_RESEAT = "reseat"
    KIND_BOT_SEAT = "bot_seat"

    KINDS = [
        (KIND_PAUSE, "暂停比赛"),
        (KIND_RESUME, "恢复比赛"),
        (KIND_ADJUST, "人工改分"),
        (KIND_CLEAR_ADJUSTMENT, "撤销改分"),
        (KIND_VIEW_HAND, "查看牌局"),
        (KIND_IMPORT_PBN, "导入 PBN"),
        (KIND_KIBITZ_DELAY, "设置观战延迟"),
        (KIND_RESEAT, "调整座位"),
        (KIND_BOT_SEAT, "电脑代打"),
    ]

    tournament = models.ForeignKey(
        "Tournament",
        on_delete=models.CASCADE,
        related_name="director_actions",
    )
    hand = models.ForeignKey(
        "Hand",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="director_actions",
    )
    actor = models.ForeignKey(
        "Player",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="director_actions",
    )
    kind = models.CharField(max_length=32, choices=KINDS)
    detail = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} ({self.tournament}): {self.detail}"


def record_director_action(
    *,
    actor: Player | None,
    kind: str,
    tournament: Tournament,
    hand: Hand | None = None,
    detail: str = "",
    dedupe_seconds: int = 0,
) -> DirectorAction | None:
    """Write one audit row, optionally folding away an identical recent one.

    `dedupe_seconds` is for the noisy case -- opening a hand's page reloads the
    browser, and each load is not a separate act of looking.
    """
    with transaction.atomic():
        if dedupe_seconds > 0:
            cutoff = timezone.now() - datetime.timedelta(seconds=dedupe_seconds)
            already = DirectorAction.objects.filter(
                actor=actor,
                kind=kind,
                tournament=tournament,
                hand=hand,
                created_at__gte=cutoff,
            ).exists()
            if already:
                return None

        return DirectorAction.objects.create(
            actor=actor,
            kind=kind,
            tournament=tournament,
            hand=hand,
            detail=detail,
        )


@admin.register(ScoreAdjustment)
class ScoreAdjustmentAdmin(admin.ModelAdmin):
    list_display = ["hand", "ns_percent", "ew_percent", "reason", "actor", "created_at"]


@admin.register(DirectorAction)
class DirectorActionAdmin(admin.ModelAdmin):
    list_display = ["created_at", "kind", "tournament", "hand", "actor", "detail"]
    list_filter = ["kind"]
    readonly_fields = [field.name for field in DirectorAction._meta.fields]

    def has_add_permission(self, request: Any) -> bool:
        # The audit log is written by the application, never by hand.
        return False

    def has_change_permission(self, request: Any, obj: Any = None) -> bool:
        return False

    def has_view_permission(self, request: Any, obj: Any = None) -> bool:
        # Read-only in the admin site: you can audit it, not rewrite it.
        return True
