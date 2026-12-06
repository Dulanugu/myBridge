"""Who may do what.

Three roles, deliberately separate:

* **管理员 (admin)** -- ``User.is_staff``.  Accounts, the admin console, the board pool.
* **裁判 (director)** -- ``Player.is_director``.  Runs tournaments and manages the board
  pool; never plays (``Tournament.sign_up_player_and_partner`` enforces that).
* **用户 (player)** -- a ``Player`` with neither flag.  Plays.

Views ask this module rather than spelling out ``is_staff`` / ``is_director``
themselves, so a rule changed here cannot leave one page behind.  The model layer keeps
the rule it needs (a director cannot sign up) next to the data it protects.
"""

from __future__ import annotations

from typing import Any

import app.models


def viewer_player(user: Any) -> app.models.Player | None:
    """The Player behind a user, or None for anonymous visitors and for staff accounts
    that never created one."""
    return getattr(user, "player", None)


def is_admin(user: Any) -> bool:
    """The account-level role: Django ``is_staff``."""
    return bool(getattr(user, "is_staff", False))


def is_director(player: app.models.Player | None) -> bool:
    """The tournament-level role."""
    return player is not None and player.is_director


def may_play(player: app.models.Player | None) -> bool:
    """Directors run events; they do not take part in them."""
    return player is not None and not player.is_director


def may_manage_boards(user: Any) -> bool:
    """The board pool is for admins and directors."""
    return is_admin(user) or is_director(viewer_player(user))


def may_start_tournament(tour: app.models.Tournament, player: app.models.Player | None) -> bool:
    """The director, or the person who created the event, calls the start."""
    if player is None:
        return False
    return is_director(player) or (
        tour.created_by_id is not None and tour.created_by_id == player.pk
    )


def may_delete_tournament(
    tour: app.models.Tournament, user: Any, player: app.models.Player | None
) -> bool:
    """Admins may delete anything; a director or the creator only before the first deal."""
    if is_admin(user):
        return True
    if not may_start_tournament(tour, player):
        return False
    return not tour.hands().exists()
