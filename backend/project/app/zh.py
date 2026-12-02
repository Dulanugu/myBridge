"""Chinese labels for user-visible strings that come from the `bridge` library.

Deliberately small.  Only these strings reach a player without passing through a
template, so only these need translating here; everything else lives in the
templates.
"""

import re
from typing import Any

__all__ = [
    "CALLS",
    "AUCTION_STATUS",
    "SEATS",
    "TOURNAMENT_STATUS",
    "call_text",
    "auction_status",
    "seat_text",
    "vulnerability_text",
    "trick_summary_text",
    "tournament_status",
    "action_text",
    "play_error",
    "call_error",
]

CALLS: dict[str, str] = {"Pass": "不叫", "Double": "加倍", "Redouble": "再加倍"}

AUCTION_STATUS: dict[str, str] = {"Incomplete": "叫牌中", "Passed Out": "四家不叫"}

SEATS: dict[str, str] = {"N": "北", "E": "东", "S": "南", "W": "西"}

TOURNAMENT_STATUS: dict[str, str] = {
    "Complete": "已结束",
    "Running": "进行中",
    "OpenForSignup": "报名中",
    "ComputingPlayCompletionDeadline": "计算中",
}

# Free-text activity labels stored in Player.last_action.
ACTIONS: dict[str, str] = {
    "logged in": "登录",
    "logged out": "退出",
    "called": "叫牌",
    "played": "出牌",
    "signed up": "报名",
    "voided signup": "取消报名",
    "moved to the suburbs": "搬到郊区",
}


def call_text(value: Any) -> str:
    return CALLS.get(str(value), str(value))


def auction_status(value: Any) -> str:
    """Translate an auction status: the two "not a contract" cases, or a Contract."""
    s = str(value)
    if s in AUCTION_STATUS:
        return AUCTION_STATUS[s]
    return contract_text(value)


def contract_text(contract: Any) -> str:
    """e.g. `3NT，东家 _randy 做庄`."""
    bid = getattr(contract, "bid", None)
    if bid is None:
        return str(contract)

    level = getattr(bid, "level", None)
    if level is None:
        return str(contract)

    denomination = getattr(bid, "denomination", None)
    name = f"{level}{'NT' if denomination is None else denomination}"

    multiplier = getattr(contract, "multiplier", 1)
    if multiplier == 2:
        name += "X"
    elif multiplier == 4:
        name += "XX"

    declarer = getattr(contract, "declarer", None)
    seat = getattr(declarer, "seat", None)
    who = getattr(declarer, "name", "")
    if seat is not None:
        who_part = f" {who}" if who else ""
        return f"定约 {name}，{seat_text(seat.value)}家{who_part} 做庄"
    return f"定约 {name}"


def seat_text(value: Any) -> str:
    return SEATS.get(str(value), str(value))


def vulnerability_text(*, ns_vulnerable: bool, ew_vulnerable: bool) -> str:
    if ns_vulnerable and ew_vulnerable:
        return "双有局"
    if not ns_vulnerable and not ew_vulnerable:
        return "双无局"
    if ns_vulnerable:
        return "南北有局"
    return "东西有局"


def trick_summary_text(value: Any) -> str:
    """Translate the `bridge` library's FinalScore.trick_summary strings."""
    s = str(value)
    if s == "Made contract exactly":
        return "正好完成定约"
    m = re.fullmatch(r"Made contract with (\d+) overtricks", s)
    if m:
        return f"完成定约，超 {m.group(1)} 墩"
    m = re.fullmatch(r"Down (\d+)", s)
    if m:
        return f"宕 {m.group(1)} 墩"
    if s == "Passed Out":
        return "四家不叫"
    return s


def tournament_status(value: Any) -> str:
    return TOURNAMENT_STATUS.get(str(value), str(value))


def action_text(value: Any) -> str:
    return ACTIONS.get(str(value), str(value))


_PLAY_NOT_NOW = re.compile(
    r"cannot play (?P<card>\S+) now[;,]?\s*\(you can only play \[(?P<legal>[^\]]*)\]\)"
)
_DONT_HOLD = re.compile(
    r"don't hold (?P<card>\S+) \(you hold \[(?P<held>[^\]]*)\]\)"
)


def play_error(message: str) -> str:
    """Translate the `bridge` library's illegal-play messages, best effort."""
    if m := _PLAY_NOT_NOW.search(message):
        return f"现在不能出 {m.group('card')}，你只能出 {m.group('legal')}。"
    if m := _DONT_HOLD.search(message):
        return f"你手里没有 {m.group('card')}，你有的是 [{m.group('held')}]。"
    if message.startswith("It's not "):
        return "还没轮到你出牌。"
    if message == "Nobody may play now":
        return "现在不该任何人出牌。"
    return message


def call_error(message: str) -> str:
    if message.startswith("It's not "):
        return "还没轮到你叫牌。"
    if message == "Nobody may call now":
        return "现在不该任何人叫牌。"
    return message
