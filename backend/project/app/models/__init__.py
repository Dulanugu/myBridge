from __future__ import annotations

import collections
import contextlib
import dataclasses
import logging
import time
from typing import Any

from django.db import connection

from .board import Board, PreDealtBoard
from .common import SEAT_CHOICES
from .hand import AuctionError, Call, Hand, HandError, Play
from .message import Message
from .official import DirectorAction, ScoreAdjustment, record_director_action
from .player import (
    PartnerException,
    PartnershipInvite,
    Player,
    PlayerException,
)
from .signups import TournamentSignup, TournamentWithdrawal
from .teaching import LessonProgress
from .tournament import RoomSeat, Tournament

__all__ = [
    "Board",
    "PreDealtBoard",
    "AuctionError",
    "Call",
    "DirectorAction",
    "Hand",
    "HandError",
    "LessonProgress",
    "Play",
    "Message",
    "NoMoreBoards",
    "PartnerException",
    "PartnershipInvite",
    "Player",
    "RoomSeat",
    "PlayerException",
    "ScoreAdjustment",
    "SeatException",
    "TableException",
    "TableHasNoHand",
    "Tournament",
    "TournamentSignup",
    "TournamentWithdrawal",
    "SEAT_CHOICES",
    "record_director_action",
]


logger = logging.getLogger(__name__)


@dataclasses.dataclass
class QueryLogger:
    calls: list[tuple[Any]] = dataclasses.field(default_factory=list)
    counter: collections.Counter = dataclasses.field(default_factory=collections.Counter)

    def __call__(self, execute, sql, params, many, context):
        self.calls.append((sql, params, many, context))

        start_time = time.time()
        try:
            rv = execute(sql, params, many, context)
        finally:
            stop_time = time.time()

        self.counter[sql] += stop_time - start_time

        return rv


# TODO -- this is awfully similar to django.test.utils.CaptureQueriesContext
@contextlib.contextmanager
def logged_queries():
    ql = QueryLogger()
    with connection.execute_wrapper(ql):
        yield ql
