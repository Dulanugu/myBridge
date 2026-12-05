"""Rows for the "正在打" panel: which hands are live, and what each viewer may call it.

Shared by the tournament page and the room page.  Both used to list nothing (the
tournament page) or a bare list of board numbers (the room page), which meant there was
no door to spectating: you had to already know a hand's URL.
"""

from __future__ import annotations

import app.models
from app.models.common import attribute_names


def live_hand_rows(
    tournament: app.models.Tournament, viewer: app.models.Player | None
) -> list[dict[str, object]]:
    hands = tournament.hands().filter(
        is_complete=False, abandoned_because__isnull=True
    ).select_related("board", *attribute_names)
    if not hands:
        return []

    try:
        multiple_tables = (
            not tournament.is_private
            and len(tournament.get_movement().table_settings_by_zb_table_number) > 1
        )
    except Exception:  # a tournament whose movement cannot be computed yet
        multiple_tables = False

    rows = []
    for hand in hands:
        seats = [getattr(hand, direction) for direction in attribute_names]
        here = viewer is not None and any(p is not None and p.pk == viewer.pk for p in seats)
        if viewer is not None and viewer.is_director:
            label = "裁判查看"
        elif here:
            label = "回到牌桌"
        else:
            label = "观战"

        rows.append(
            {
                "pk": hand.pk,
                "board_number": hand.board.display_number,
                "table": hand.table_display_number,
                "multiple_tables": multiple_tables,
                "label": label,
            }
        )
    return rows