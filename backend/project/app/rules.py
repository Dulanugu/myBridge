"""The one place `app` is allowed to talk to the rules library.

`bridge` currently supplies dealing, auctions, contracts, card play and scoring. It
has no declared licence (see docs/upstream.md), so keeping every direct import in
this module is what makes replacing it -- or negotiating a licence -- a one-file
change instead of a hunt through the models and views.

Import the names you need from here rather than from `bridge.*` directly. Tests may
still import the library directly when they are deliberately testing the library
itself.
"""

from __future__ import annotations

from bridge.auction import Auction, AuctionException
from bridge.card import Card, Rank, Suit
from bridge.contract import Bid, Call, Contract, Double, Pass, Redouble
from bridge.main import sample_auction, sample_deal
from bridge.seat import Seat
from bridge.table import Hand, Player, Table
from bridge.xscript import CBS, BrokenDownScore, HandTranscript, PlayError

# Module aliases so callers that are easiest to keep as `rules.card.Card` (the
# views) do not have to import the library themselves.
from bridge import auction, card, contract, seat, table, xscript  # noqa: E402

__all__ = [
    "Auction",
    "AuctionException",
    "Bid",
    "BrokenDownScore",
    "CBS",
    "Call",
    "Card",
    "Contract",
    "Double",
    "Hand",
    "HandTranscript",
    "Pass",
    "PlayError",
    "Player",
    "Rank",
    "Redouble",
    "Seat",
    "Suit",
    "Table",
    "sample_auction",
    "sample_deal",
]
