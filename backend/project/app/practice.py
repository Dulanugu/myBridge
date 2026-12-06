"""练习桌：一个人 + 三个电脑，随便打一副，不计成绩。

两个职责：

* `create_practice_hand()` 开一桌：给玩家配三个机器人（搭档一个、对手两个），
  发一副新牌，坐好，返回这一局。
* `advance_bots()` 让机器人接着动，直到轮到人类或者这一局结束。

机器人走的是 `app.ai_bot.decide_call()` / `decide_play()`：配了 Claude 就用 Claude，
没配就退化成「标准美国叫牌 + 出最小的合法牌」。练习桌不追求棋力，只求能走完流程。
"""

from __future__ import annotations

import logging
import random

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

import app.ai_bot
import app.models
from app.rules import Pass, Seat

logger = logging.getLogger(__name__)

# 练习局的有效期。一副牌而已，给三个小时绰绰有余；到期后时钟会把它结算掉，
# 顺手把还指着它的座位（包括三个机器人）放出来。以前是 3650 天，等于永不过期，
# 于是「关掉浏览器」的练习局会一直占着四个座位。
_PRACTICE_DEADLINE = timezone.timedelta(hours=3)

_MAX_BOT_STEPS = 200


def _new_bot() -> app.models.Player:
    return app.models.Player.objects.create_synthetic()


def _free_seats(hand: app.models.Hand) -> None:
    """Unseat everybody still pointing at `hand`, bots included.

    `Player.abandon_my_hand` leaves the other three seated when the hand is
    already complete (it only stops pointing *us* at it), and a completed
    practice hand would otherwise keep its three bots "in play" forever, so the
    next deal would fail with "Cannot seat _randy because they are currently
    playing ...".
    """
    app.models.Player.objects.filter(current_hand=hand).update(
        current_hand=None, random_state=None
    )

    # 练习局被腾空 = 这局不会再有下文了，留个记号，免得它一直挂着“进行中”。
    if hand.board.group == PRACTICE_GROUP and not hand.is_complete:
        if hand.abandoned_because is None:
            hand.abandoned_because = "练习结束"
            hand.save(update_fields=["abandoned_because"])


def _tidy_finished_practice_hands() -> None:
    """Unseat anybody left sitting at a practice hand that is over -- or that stopped.

    A completed hand stops pointing its human at itself but leaves the three bots
    seated, so without this the players list fills up with robots that are
    "playing" hands finished hours ago.

    A hand that was never finished counts too: closing the browser mid-hand used to
    leave those three bots (and the human) seated forever, because nothing else ever
    touches a practice hand again.
    """
    cutoff = timezone.now() - app.models.hand.STALE_HAND_AFTER
    over = app.models.Hand.objects.filter(board__group=PRACTICE_GROUP).filter(
        Q(is_complete=True)
        | Q(abandoned_because__isnull=False)
        | Q(last_action_time__lt=cutoff)
    )

    # Mark the silent ones as abandoned so they stop showing up as "in progress".
    for hand in over.filter(is_complete=False, abandoned_because__isnull=True):
        hand.abandoned_because = "练习超时"
        hand.save(update_fields=["abandoned_because"])

    app.models.Player.objects.filter(current_hand__in=over).update(
        current_hand=None, random_state=None
    )


def _partner_bots() -> tuple[app.models.Player, app.models.Player]:
    """Two synthetic players, partnered with each other and not currently seated."""
    candidates = (
        app.models.Player.objects.filter(
            synthetic=True, partner__isnull=False, current_hand__isnull=True
        )
        .select_related("partner")
        .order_by("-pk")
    )
    for p in candidates:
        mate = p.partner
        if mate is not None and mate.synthetic and mate.pk != p.pk:
            if mate.current_hand_id is None:
                return p, mate

    a, b = _new_bot(), _new_bot()
    a.partner = b
    b.partner = a
    a.save(update_fields=["partner"])
    b.save(update_fields=["partner"])
    return a, b


def _seat_bots(player: app.models.Player) -> tuple[app.models.Player, app.models.Player]:
    """Return (partner_of_human, opponent_1, opponent_2) as three synthetic players.

    The partner seat is filled by a throwaway synthetic player: practice hands are
    not scored, and quietly marrying the human to a bot would show up in their
    partnership card and in the players list as though it were a real pairing.
    """
    partner = player.partner
    if not (partner is not None and getattr(partner, "synthetic", False)):
        partner = _new_bot()
    elif partner.current_hand_id is not None:
        _free_seats(partner.current_hand)
        partner.refresh_from_db()

    opp1, opp2 = _partner_bots()

    # 保险起见：这三个座位上的人如果还指着别的（比如上一局练习），先把他们腾出来。
    for p in (partner, opp1, opp2):
        if p.current_hand_id is not None:
            _free_seats(p.current_hand)
            p.refresh_from_db()

    return partner, opp1, opp2


class PracticeUnavailable(Exception):
    """The player is stuck in a hand that is not a practice hand."""

    def __init__(self, hand: app.models.Hand) -> None:
        self.hand = hand
        super().__init__(f"already playing {hand}")


# 练习局的牌副用这个 group 字母做标记；正式比赛的牌组只用 A..K 附近，不会撞上。
PRACTICE_GROUP = app.models.common.PRACTICE_BOARD_GROUP


def _is_practice_hand(hand: app.models.Hand) -> bool:
    return hand.board.group == PRACTICE_GROUP


def create_practice_hand(
    player: app.models.Player, *, difficulty: str = "easy"
) -> app.models.Hand:
    """Deal one hand of "you and three bots", and seat everybody.

    A player already seated at a *practice* hand gets a fresh deal (the old one is
    abandoned).  A player seated at any other hand is refused, because silently
    unseating them would lose a hand that counts.

    `difficulty` is "easy" (play the lowest legal card) or "normal" (let the
    double-dummy solver choose). The auction is always Pass, both for simplicity and
    to keep the human declarer.
    """
    current = player.current_hand
    _tidy_finished_practice_hands()
    if current is not None:
        player.refresh_from_db()
        # The tidy above can be what released this seat, so `current` may be gone now.
        current = player.current_hand
        if current is None:
            pass
        elif _is_practice_hand(current):
            if not current.is_complete and not current.is_abandoned:
                player.abandon_my_hand(reason="重新开一桌练习", advance_round=False)
            # 已经打完的练习局，另外三家还指着它，得一起腾出来。
            _free_seats(current)
            player.refresh_from_db()
        elif current.is_stale:
            # Same trap as in tournament signup: a dead hand is holding the seat.
            player.abandon_my_hand(reason="长时间无人出牌，自动离桌")
            player.refresh_from_db()
        elif not current.is_complete and not current.is_abandoned:
            raise PracticeUnavailable(current)

    if difficulty not in ("easy", "normal"):
        difficulty = "easy"

    with transaction.atomic():
        tournament = app.models.Tournament.objects.create(
            auto_play_after_seconds=60,
            practice_difficulty=difficulty,
            is_practice=True,
        )

        # TournamentManager.create() refuses to accept a deadline from non-test
        # code (it wants to compute one), so set it after the fact.
        app.models.Tournament.objects.filter(pk=tournament.pk).update(
            play_completion_deadline=timezone.now() + _PRACTICE_DEADLINE,
            completed_at=None,
        )
        tournament.refresh_from_db()

        board, _created = app.models.Board.objects.get_or_create_from_display_number(
            display_number=random.randint(1, 16),
            tournament=tournament,
            group=PRACTICE_GROUP,
        )
        # 让练习者第一个叫牌：否则电脑先开叫，练习者常常整局都是明手，什么都点不到。
        board.dealer = "S"
        board.save(update_fields=["dealer"])

        partner, opp1, opp2 = _seat_bots(player)

        hand = app.models.Hand.objects.create(
            board=board,
            table_display_number=1,
            North=partner,
            East=opp1,
            South=player,
            West=opp2,
        )

    logger.info("Practice hand %s dealt for %s", hand.pk, player.name)
    return hand


def advance_bots_for_tournament(tournament: app.models.Tournament) -> int:
    """Let the computers move in every unfinished hand of this tournament.

    A tournament has a hand at each table, and the human is only at one of them: the
    other tables are all computers, and they need to play for the board to have a
    result.  Every hand, not just the first one: with two tables, taking `.first()`
    means a table whose turn belongs to a human blocks the other table forever.
    Finishing a board also deals the next one, so repeat until nobody moves.
    """
    if tournament.play_completion_deadline_has_passed():
        # The clock is about to abandon these hands; playing them would raise.
        return 0

    moved_total = 0
    for _ in range(8):
        hands = list(
            app.models.Hand.objects.filter(
                board__tournament=tournament,
                is_complete=False,
                abandoned_because__isnull=True,
            ).order_by("pk")
        )
        if not hands:
            break
        moved = 0
        for hand in hands:
            hand.refresh_from_db()
            if hand.is_complete or hand.is_abandoned:
                continue
            moved += advance_bots(hand)
        moved_total += moved
        if moved == 0:
            break

    return moved_total


def advance_bots(hand: app.models.Hand) -> int:
    """Let every bot-controlled seat act, until it's a human's turn or the hand ends.

    Returns how many calls/plays were made, which is handy for logging and tests.
    """
    moved = 0
    client = app.ai_bot.client_if_enabled()
    is_practice = _is_practice_hand(hand)

    # A claim waits on the defenders.  When both defenders are computers there is
    # nobody to answer it, so they agree, and the hand settles.
    if hand.has_pending_claim:
        declarer, dummy = hand.model_declarer, hand.model_dummy
        excluded = {p.pk for p in (declarer, dummy) if p is not None}
        defenders = [
            p
            for p in (hand.North, hand.East, hand.South, hand.West)
            if p is not None and p.pk not in excluded
        ]
        if defenders and all(p.effective_allow_bot_to_play_for_me for p in defenders):
            hand.accept_claim(player=defenders[0])
            logger.debug("bot defenders accepted the claim on %s", hand)
            return moved + 1
    difficulty = hand.board.tournament.practice_difficulty if is_practice else "easy"

    for _ in range(_MAX_BOT_STEPS):
        if hand.is_complete or hand.is_abandoned:
            break

        seat = hand.next_seat_to_call
        if seat is not None:
            actor = hand.player_who_controls_seat(seat, right_this_second=False)
            if not actor.effective_allow_bot_to_play_for_me:
                break

            # 练习桌：电脑一律「不叫」。这样练习者永远是庄家，能完整地叫一次、
            # 并且亲手把两副牌（自己的 + 明手的）都打一遍。电脑跟着叫的话，
            # 练习者常常整局都是明手，什么都没得点。
            if is_practice:
                hand.add_call(call=Pass)
                logger.debug("practice bot %s passed", actor.name)
                moved += 1
                continue

            call, reason = app.ai_bot.decide_call(client, hand.get_xscript(), seat)
            hand.add_call(call=call)
            logger.debug("practice bot %s called %s (%s)", actor.name, call, reason)
            moved += 1
            continue

        seat = hand.next_seat_to_play
        if seat is None:
            break

        actor = hand.player_who_controls_seat(seat, right_this_second=False)
        if not actor.effective_allow_bot_to_play_for_me:
            break

        xscript = hand.get_xscript()
        my_hand = xscript.dealt_cards_by_seat[seat]
        if my_hand is None:
            break
        already_played = {p.card for p in xscript.plays() if p.seat == seat}
        legal = xscript.legal_cards(some_cards=[c for c in my_hand if c not in already_played])
        if not legal:
            break

        if is_practice and difficulty == "normal":
            try:
                card, reason = xscript.slightly_less_dumb_play().card, "练习：普通难度"
            except Exception:
                logger.exception("Double-dummy practice play failed; using the easy bot")
                card, reason = app.ai_bot.decide_play(None, xscript, seat, legal)
        elif is_practice:
            card, reason = app.ai_bot.decide_play(None, xscript, seat, legal)
        else:
            card, reason = app.ai_bot.decide_play(client, xscript, seat, legal)
        hand.add_play_from_model_player(player=actor, card=card)
        logger.debug("practice bot %s played %s (%s)", actor.name, card, reason)
        moved += 1

    return moved


def seat_of(player: app.models.Player) -> Seat | None:
    hand = player.current_hand
    if hand is None:
        return None
    letter = hand.direction_letters_by_player.get(player)
    return Seat(letter) if letter else None
