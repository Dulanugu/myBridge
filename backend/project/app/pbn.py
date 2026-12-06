"""PBN 导入导出。

PBN 是桥牌界的通用牌局格式（发牌、叫牌、打牌、结果都能写进去）。这里做两件事：

* 把一副已经存在库里的牌导出成 PBN，方便交给别的工具（BBO、双明手分析器、
  教学题库）或者留档；
* 把一份 PBN 里的发牌读进来，生成可以打的 `Board`。

导入部分只解析发牌需要的几个标签（`Board` `Dealer` `Vulnerable` `Deal`），
并且自己校验 52 张牌不重不漏——不认识的标签一律忽略，不因为多一个
`[Score "MP"]` 就拒绝整份文件。导出用 `endplay` 的 PBN 写出器，保证标签格式
符合规范。
"""

from __future__ import annotations

import dataclasses
import re
from typing import TYPE_CHECKING

from django.db import models, transaction
from endplay.parsers.pbn import Board as PBNBoard
from endplay.parsers.pbn import Deal, Vul, dumps
from endplay.parsers.pbn import Player as PBNPlayer
from endplay.types import Contract as PBNContract
from endplay.types import Denom, Penalty

import app.models.common
from app.rules import Card, Seat

if TYPE_CHECKING:
    from app.models import Hand, Tournament

SEATS_CLOCKWISE = ("N", "E", "S", "W")
SUIT_LETTER = {"♠": "S", "♥": "H", "♦": "D", "♣": "C"}
LETTER_SUIT = {letter: symbol for symbol, letter in SUIT_LETTER.items()}
SUITS_HIGH_TO_LOW = ("S", "H", "D", "C")
RANKS_HIGH_TO_LOW = "AKQJT98765432"

_PBN_TAG = re.compile(r'^\[(\w+)\s+"([^"]*)"\]', re.MULTILINE)
_PBN_RECORD_SPLIT = re.compile(r"\n\s*\n")

_PBN_PLAYERS = {
    "N": PBNPlayer.north,
    "E": PBNPlayer.east,
    "S": PBNPlayer.south,
    "W": PBNPlayer.west,
}
_PBN_VULS = {
    (False, False): Vul.none,
    (True, False): Vul.ns,
    (False, True): Vul.ew,
    (True, True): Vul.both,
}

_PBN_DENOMS = {
    "S": Denom.spades,
    "H": Denom.hearts,
    "D": Denom.diamonds,
    "C": Denom.clubs,
    "N": Denom.nt,
}

_PBN_PENALTIES = {
    "": Penalty.passed,
    "X": Penalty.doubled,
    "XX": Penalty.redoubled,
}


class PBNError(ValueError):
    """The text is not PBN we can turn into boards."""


@dataclasses.dataclass(frozen=True)
class ParsedDeal:
    display_number: int
    dealer: str
    ns_vulnerable: bool
    ew_vulnerable: bool
    cards_by_direction: dict[str, str]
    """我们的 `Board` 用的 26 字符一串的格式，按 N/E/S/W 键控。"""


def _rank_key(symbol: str) -> int:
    return RANKS_HIGH_TO_LOW.index(symbol[1:])


def deal_string_from_board(board: app.models.Board) -> str:
    """`N:AKQJ.T987.654.32 ...`，四家从北开始顺时针。"""
    hands = []
    for direction in SEATS_CLOCKWISE:
        cards = board.cards_for_seat(Seat(direction))
        by_suit: dict[str, list[str]] = {suit: [] for suit in SUITS_HIGH_TO_LOW}
        for card in cards:
            symbol = card.serialize()
            by_suit[SUIT_LETTER[symbol[0]]].append(symbol)
        assert sum(len(v) for v in by_suit.values()) == 13, board
        hands.append(
            ".".join(
                "".join(symbol[1:] for symbol in sorted(by_suit[suit], key=_rank_key))
                for suit in SUITS_HIGH_TO_LOW
            )
        )
    return "N:" + " ".join(hands)


def _pbn_contract(hand: Hand) -> PBNContract | None:
    """The result endplay's writer should put in Contract/Result/Declarer.

    None means "not known yet", and the writer emits its own `?` tags.  We do not put
    those three tags in `info` as well: that used to make every export carry each tag
    twice, and a reader (ours included) takes the first occurrence, which was the `?`.
    """
    auction = hand.get_xscript().auction
    contract = auction.status
    if not getattr(auction, "found_contract", False):
        return None
    declarer = auction.declarer
    if declarer is None:
        return None

    score = hand.final_score()
    if score is None:
        # The contract is settled but the hand is not: result unknown.
        return None

    bid = contract.bid
    denom_letter = bid.serialize().upper()[-1]
    denom = _PBN_DENOMS.get(denom_letter)
    if denom is None:
        return None
    level = bid.level
    declarer_is_ns = declarer.seat.value in ("N", "S")
    tricks = score.north_south_tricks if declarer_is_ns else score.east_west_tricks
    penalty = _PBN_PENALTIES.get(str(contract.multiplier or ""))
    if penalty is None:
        return None

    return PBNContract(
        level=level,
        denom=denom,
        declarer=_PBN_PLAYERS[declarer.seat.value],
        penalty=penalty,
        result=tricks - (level + 6),
    )


def _result_text(hand: Hand) -> tuple[str, str, str]:
    """(Contract, Result, Declarer) 三个 PBN 标签的值；没有定约就留空。"""
    auction = hand.get_xscript().auction
    contract = auction.status
    if not getattr(auction, "found_contract", False):
        return "", "", ""

    declarer = auction.declarer
    if declarer is None:
        return "", "", ""

    score = hand.final_score()
    if score is None:
        # 还没打完：定约已经叫出来了，但结果未知。PBN 允许 Result 为空。
        return contract.bid.serialize(), "", declarer.seat.value
    if score == 0:
        return "", "0", declarer.seat.value

    tricks = score.north_south_tricks if declarer.seat.value in "NS" else score.east_west_tricks
    return contract.bid.serialize(), str(tricks), declarer.seat.value


def pbn_for_hand(hand: Hand) -> str:
    board = hand.board
    pbn_board = PBNBoard()
    pbn_board.deal = Deal(deal_string_from_board(board))
    pbn_board.dealer = _PBN_PLAYERS[board.dealer]
    pbn_board.vul = _PBN_VULS[(board.ns_vulnerable, board.ew_vulnerable)]
    pbn_board.board_num = board.display_number

    pbn_board.contract = _pbn_contract(hand)
    pbn_board.info = {
        "Event": f"myBridge #{board.tournament.display_number}",
        "Site": "myBridge",
        "Date": hand.created.date().isoformat(),
        "Round": str(hand.table_display_number),
        "Scoring": "MP",
        "North": hand.North.name,
        "East": hand.East.name,
        "South": hand.South.name,
        "West": hand.West.name,
    }

    text = dumps([pbn_board])
    if pbn_board.contract is not None:
        return text

    # No result was available, so endplay wrote its own Contract/Result/Declarer
    # placeholders.  Replace them with ours, which may know the contract already.
    contract, result, declarer = _result_text(hand)
    if not (contract or declarer):
        return text

    placeholders = {'[Contract "?"]', '[Result "?"]', '[Declarer "?"]'}
    lines = [line for line in text.splitlines() if line not in placeholders]
    lines.extend(
        [
            f'[Contract "{contract}"]',
            f'[Result "{result}"]',
            f'[Declarer "{declarer}"]',
        ]
    )
    return "\n".join(lines) + "\n"


def pbn_for_tournament(tournament: Tournament) -> str:
    """每一副牌一条 PBN 记录。练习局和练习牌不导出。"""
    hands = [
        h
        for h in tournament.hands().select_related("board")
        if h.board.group != app.models.common.PRACTICE_BOARD_GROUP
    ]
    return "".join(pbn_for_hand(h) + "\n" for h in hands)


# ── 导入 ──────────────────────────────────────────────────────────────────────


def _tags_of(record: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for name, value in _PBN_TAG.findall(record):
        tags.setdefault(name, value)
    return tags


def _vulnerability(tags: dict[str, str]) -> tuple[bool, bool]:
    raw = (tags.get("Vulnerable") or tags.get("Vul") or "None").strip().upper()
    match raw:
        case "NS":
            return (True, False)
        case "EW":
            return (False, True)
        case "ALL" | "BOTH":
            return (True, True)
        case _:
            return (False, False)


def _dealer_letter(tags: dict[str, str], display_number: int) -> str:
    raw = (tags.get("Dealer") or "").strip().upper()
    if raw in SEATS_CLOCKWISE:
        return raw
    # PBN 说没有 Dealer 标签时由 Board 号推出：第 1 副北发牌，顺时针轮。
    return SEATS_CLOCKWISE[(display_number - 1) % 4]


def _parse_deal(deal_text: str) -> dict[str, list[str]]:
    """`N:...` → {方向: [牌, ...]}，每手必须是 13 张。"""
    text = deal_text.strip()
    if not text:
        raise PBNError("这条记录没有 Deal 标签。")

    first = "N"
    if ":" in text.split(" ", maxsplit=1)[0]:
        first, text = text.split(":", maxsplit=1)

    first = first.strip().upper()
    if first not in SEATS_CLOCKWISE:
        raise PBNError(f"Deal 标签的第一个座位 {first!r} 不是 N/E/S/W。")

    hands = text.split()
    if len(hands) != 4:
        raise PBNError(f"Deal 里应该有 4 手牌，实际是 {len(hands)} 手。")

    start = SEATS_CLOCKWISE.index(first)
    rv: dict[str, list[str]] = {}
    for offset, hand_text in enumerate(hands):
        direction = SEATS_CLOCKWISE[(start + offset) % 4]
        if hand_text == "-":
            raise PBNError(f"{direction} 家的牌没有给出，无法导入。")

        suits = hand_text.split(".")
        if len(suits) != 4:
            raise PBNError(f"{direction} 家的牌应该有 4 门花色：{hand_text!r}")

        symbols: list[str] = []
        for suit, ranks in zip(SUITS_HIGH_TO_LOW, suits):
            for rank in ranks.upper():
                if rank not in RANKS_HIGH_TO_LOW:
                    raise PBNError(f"看不懂的牌 {rank!r}（{direction} 家）。")
                symbol = LETTER_SUIT[suit] + rank
                try:
                    Card.deserialize(symbol)
                except Exception as e:
                    raise PBNError(f"看不懂的牌 {symbol!r}：{e}") from e
                symbols.append(symbol)
        if len(symbols) != 13:
            raise PBNError(f"{direction} 家有 {len(symbols)} 张牌，不是 13 张。")
        rv[direction] = symbols

    all_cards = [c for hand in rv.values() for c in hand]
    if len(set(all_cards)) != 52:
        raise PBNError("四个方向的牌有重复或者缺失。")
    return rv


def parse_pbn(text: str) -> list[ParsedDeal]:
    """读入一份 PBN 文本里的所有发牌。"""
    if not text.strip():
        raise PBNError("文件是空的。")

    parsed: list[ParsedDeal] = []
    for record in _PBN_RECORD_SPLIT.split(text):
        tags = _tags_of(record)
        if "Deal" not in tags:
            continue

        try:
            display_number = int((tags.get("Board") or "").strip())
        except ValueError:
            display_number = len(parsed) + 1

        dealer = _dealer_letter(tags, display_number)
        ns_vulnerable, ew_vulnerable = _vulnerability(tags)
        cards = _parse_deal(tags["Deal"])
        parsed.append(
            ParsedDeal(
                display_number=display_number,
                dealer=dealer,
                ns_vulnerable=ns_vulnerable,
                ew_vulnerable=ew_vulnerable,
                cards_by_direction={
                    direction: "".join(
                        card.serialize()
                        for card in sorted(Card.deserialize(symbol) for symbol in symbols)
                    )
                    for direction, symbols in cards.items()
                },
            )
        )

    if not parsed:
        raise PBNError("这份 PBN 里没有找到任何带 Deal 的记录。")
    return parsed


def import_pbn_into_tournament(
    *, text: str, tournament: Tournament, group: str
) -> list[app.models.Board]:
    """把 PBN 的发牌写成 `Board`，编号接在已有牌副后面。"""
    from app.models import Board

    if len(group) != 1:
        raise PBNError("牌副分组只能是一个字母。")

    deals = parse_pbn(text)
    created: list[Board] = []

    with transaction.atomic():
        next_number = (
            Board.objects.filter(tournament=tournament).aggregate(
                max_number=models.Max("display_number")
            )["max_number"]
            or 0
        ) + 1

        for offset, deal in enumerate(deals):
            display_number = next_number + offset
            created.append(
                Board.objects.create(
                    tournament=tournament,
                    display_number=display_number,
                    group=group,
                    dealer=deal.dealer,
                    ns_vulnerable=deal.ns_vulnerable,
                    ew_vulnerable=deal.ew_vulnerable,
                    north_cards=deal.cards_by_direction["N"],
                    east_cards=deal.cards_by_direction["E"],
                    south_cards=deal.cards_by_direction["S"],
                    west_cards=deal.cards_by_direction["W"],
                )
            )

    return created
