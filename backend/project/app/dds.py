"""双明手（double dummy）分析：这副牌理论上最多能拿几墩。

`endplay` 自带 DDS 求解器（就是 Docker 构建时编译的那套 C++ 库）。这里只做
一件事：把一副已经发好的牌塞进去，拿回“每个将牌、每个座位最多几墩”，
用来做复盘——打完的牌局旁边显示理论值，能看出哪一墩打亏了。

求解有成本（几十到几百毫秒），所以结果按 board 缓存；分析失败（牌不合法、
库没装好）时返回 None，页面照常显示。
"""

from __future__ import annotations

import dataclasses
import logging

from django.core.cache import cache

import app.pbn

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60 * 60 * 24
DENOMINATION_LABELS = {
    "S": "♠",
    "H": "♥",
    "D": "♦",
    "C": "♣",
    "NT": "无将",
}
SEATS = ("N", "E", "S", "W")


@dataclasses.dataclass(frozen=True)
class DoubleDummy:
    # denomination -> seat -> tricks (0-13)
    tricks: dict[str, dict[str, int]]
    best_for_ns: int
    best_for_ew: int

    def rows(self) -> list[dict]:
        return [
            {
                "denomination": label,
                "north": self.tricks[letter]["N"],
                "east": self.tricks[letter]["E"],
                "south": self.tricks[letter]["S"],
                "west": self.tricks[letter]["W"],
            }
            for letter, label in DENOMINATION_LABELS.items()
            if letter in self.tricks
        ]


def _cache_key(board_pk: int) -> str:
    return f"app:dds:board:{board_pk}"


def analyse_board(board) -> DoubleDummy | None:
    """The DD table for `board`, or None if we cannot compute it."""
    cached = cache.get(_cache_key(board.pk))
    if isinstance(cached, DoubleDummy):
        return cached

    try:
        from endplay.dds import calc_dd_table
        from endplay.types import Deal

        table = calc_dd_table(Deal(app.pbn.deal_string_from_board(board)))
        raw = table.to_list()
    except Exception:
        logger.debug("DDS analysis failed for board %s", board.pk, exc_info=True)
        return None

    denominations = ["S", "H", "D", "C", "NT"]
    tricks = {
        denomination: {
            seat: int(raw[index][position]) for position, seat in enumerate(SEATS)
        }
        for index, denomination in enumerate(denominations)
        if index < len(raw)
    }

    rv = DoubleDummy(
        tricks=tricks,
        best_for_ns=max(
            max(seat_tricks["N"], seat_tricks["S"]) for seat_tricks in tricks.values()
        ),
        best_for_ew=max(
            max(seat_tricks["E"], seat_tricks["W"]) for seat_tricks in tricks.values()
        ),
    )
    cache.set(_cache_key(board.pk), rv, CACHE_SECONDS)
    return rv
