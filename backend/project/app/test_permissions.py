"""The role table in ``app.permissions``, pinned down.

Three roles, deliberately separate:

* 管理员 -- ``User.is_staff``
* 裁判   -- ``Player.is_director`` (never plays)
* 用户   -- a Player with neither flag (plays)

Views ask ``app.permissions`` instead of spelling the rules out themselves; these tests
say what it answers, so a change there has to be a deliberate one.
"""

import pytest
from django.contrib.auth import models as auth_models

import app.models
from app import permissions


def _a_player(name: str, *, staff: bool = False, director: bool = False) -> app.models.Player:
    user = auth_models.User.objects.create_user(name, is_staff=staff)
    return app.models.Player.objects.create(user=user, is_director=director)


@pytest.mark.django_db
def test_the_three_roles_do_not_bleed_into_each_other() -> None:
    admin = _a_player("admin", staff=True)
    director = _a_player("director", director=True)
    player = _a_player("player")

    assert permissions.is_admin(admin.user)
    assert not permissions.is_director(admin)
    assert not permissions.is_admin(director.user)
    assert permissions.is_director(director)

    assert permissions.may_play(player)
    assert not permissions.may_play(director)
    # An admin account may also have a Player and play; only the director role is
    # barred from the table.
    assert permissions.may_play(admin)

    assert permissions.may_manage_boards(admin.user)
    assert permissions.may_manage_boards(director.user)
    assert not permissions.may_manage_boards(player.user)
    assert not permissions.may_manage_boards(auth_models.AnonymousUser())
