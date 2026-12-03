"""叫牌解释：每个叫品一句话，用于按钮的悬停 / 长按提示。

这里写的是最常用的自然叫牌（5 张高花、1NT 15–17）。它不是约定卡，也不打算
取代搭档之间的约定；只是让第一次上桌的人知道每个按钮大概在说什么。
真要改体系，改这一个文件就行。
"""

from __future__ import annotations

from app import rules

_BID_NOTES: dict[str, str] = {
    "1C": "开叫：13 点以上，梅花至少 3 张（常用来表示没有五张高花的均型牌）。",
    "1D": "开叫：13 点以上，方块至少 3 张。",
    "1H": "开叫：13 点以上，红心至少 5 张。",
    "1S": "开叫：13 点以上，黑桃至少 5 张。",
    "1N": "开叫：15–17 点，均型牌，没有五张高花。",
    "2C": "开叫：强牌，通常是 22 点以上的均型，或者有 9 个赢墩的强牌。",
    "2D": "开叫：弱二，6 张方块，6–10 点。",
    "2H": "开叫：弱二，6 张红心，6–10 点。",
    "2S": "开叫：弱二，6 张黑桃，6–10 点。",
    "2N": "开叫：20–21 点，均型牌。",
    "3C": "开叫：阻击，7 张以上梅花，6–10 点。",
    "3D": "开叫：阻击，7 张以上方块，6–10 点。",
    "3H": "开叫：阻击，7 张以上红心，6–10 点。",
    "3S": "开叫：阻击，7 张以上黑桃，6–10 点。",
    "3N": "开叫：25–27 点均型。叫牌中则是“想打 3NT”，请同伴决定。",
    "4H": "通常表示长红心，牌型好，想直接成局。",
    "4S": "通常表示长黑桃，牌型好，想直接成局。",
    "5C": "想打 5♣ 成局；叫牌中也可能是在问关键张（看搭档约定）。",
    "5D": "想打 5♦ 成局。",
    "6C": "小满贯尝试：6♣。",
    "6D": "小满贯尝试：6♦。",
    "6H": "小满贯尝试：6♥。",
    "6S": "小满贯尝试：6♠。",
    "6N": "小满贯尝试：6NT。",
    "7C": "大满贯：7♣。",
    "7D": "大满贯：7♦。",
    "7H": "大满贯：7♥。",
    "7S": "大满贯：7♠。",
    "7N": "大满贯：7NT。",
}

_SPECIAL_NOTES: dict[str, str] = {
    "Pass": "不叫。连续三家不叫，最后一个叫品成为定约。",
    "Double": "加倍：惩罚对方，或者（更常见）要求搭档继续叫。分数翻倍。",
    "Redouble": "再加倍：对方加倍之后，你认为定约稳成，分数再翻一倍。",
}


def explain(call) -> str:
    """One sentence about `call`, or "" when we have nothing useful to say."""
    serialized = call.serialize() if hasattr(call, "serialize") else str(call)
    note = _SPECIAL_NOTES.get(serialized)
    if note is None:
        note = _BID_NOTES.get(serialized.upper().replace("NT", "N"))
    if note is None:
        return ""

    level = getattr(call, "level", None)
    if level is not None and serialized.upper().startswith(str(level)) and level >= 4:
        note += f"（{level} 阶需要有相应的墩数。）"
    return note


def is_a_bid(call) -> bool:
    return isinstance(call, rules.contract.Bid)
