"""The rules adapter must be the only production code that imports `bridge`."""

from __future__ import annotations

import pathlib
import re

import app.rules


def test_adapter_exports_the_names_the_app_uses() -> None:
    for name in (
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
    ):
        assert hasattr(app.rules, name), f"app.rules is missing {name}"


def test_only_the_adapter_imports_bridge() -> None:
    app_dir = pathlib.Path(__file__).parent
    direct_import = re.compile(r"^\s*(?:import\s+bridge\b|from\s+bridge\b)")

    offending = []
    for path in app_dir.rglob("*.py"):
        relative = path.relative_to(app_dir)
        if relative.parts[0] == "migrations":
            continue
        if relative.name == "rules.py" or relative.name == "testutils.py":
            continue
        if relative.name == "tests.py" or relative.name.startswith("test_"):
            continue

        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if direct_import.match(line):
                offending.append(f"{relative}:{lineno}: {line.strip()}")

    assert not offending, "production code must import app.rules instead of bridge:\n" + "\n".join(
        offending
    )


def test_the_adapter_can_deal_and_parse() -> None:
    deck = app.rules.Card.deck()
    assert len(deck) == 52
    assert app.rules.Seat.NORTH.value == "N"
    assert app.rules.Bid.deserialize("1N").level == 1
    assert app.rules.Card.deserialize("♠A").serialize() == "♠A"
