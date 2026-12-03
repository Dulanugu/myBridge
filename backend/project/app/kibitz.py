"""观战延迟：不让旁观者实时看到正在进行的牌局。

正式比赛里，摸清另一桌打到哪一手是有价值的。`Tournament.kibitz_delay_seconds`
让非参赛者看到的牌局停在 N 秒之前——按 `Call` / `Play` 的 `created` 截断重建，
不是把页面延迟刷新。参赛者与裁判不受影响。

`views.hand` 在渲染前调用 `apply()`；它把截止时间挂在 hand 实例上，
`Hand.get_xscript()` 看见就按截断的记录重建。PBN 导出也走同一条路，
所以导出不是绕过延迟的后门。
"""

from __future__ import annotations

import datetime

from django.utils import timezone

import app.visibility

# The attribute `Hand.get_xscript()` looks for. Kept in one place so the model and
# this module cannot disagree about its spelling.
CUTOFF_ATTRIBUTE = "_xscript_cutoff"


def applies(*, hand, viewer) -> bool:
    if hand.board.tournament.kibitz_delay_seconds <= 0:
        return False
    if hand.is_complete or hand.is_abandoned:
        return False
    if viewer is None:
        return False
    return not viewer.is_director and viewer.pk not in hand.player_pks()


def apply(hand, viewer) -> None:
    """Stamp `hand` so every later `get_xscript()` stops at the delayed moment."""
    if not applies(hand=hand, viewer=viewer):
        return

    if (
        app.visibility.hand_access(hand=hand, viewer=viewer).mode
        is app.visibility.HandViewMode.forbidden
    ):
        return

    delay = hand.board.tournament.kibitz_delay_seconds
    setattr(
        hand,
        CUTOFF_ATTRIBUTE,
        timezone.now() - datetime.timedelta(seconds=delay),
    )
