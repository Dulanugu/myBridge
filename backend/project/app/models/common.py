from __future__ import annotations

import bridge.seat

# {"N": "NORTH", "E": "EAST", "S": "SOUTH", "W": "WEST"}
SEAT_CHOICES: dict[str, str] = {v.value: v.name for v in bridge.seat.Seat.__members__.values()}
# ["North", "East", "South", "West"]
attribute_names = [s.name for s in bridge.seat.Seat]

# 练习桌的牌副用这个 group 字母标记。练习局没有赛制、没有轮转，所以发牌、打完、
# 算分这些地方都要认得它。见 app/practice.py。
PRACTICE_BOARD_GROUP = "P"
