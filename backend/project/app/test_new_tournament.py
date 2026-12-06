"""Creating a tournament without a partner should still leave you able to play it."""

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse

import app.models


@pytest.mark.django_db
def test_creating_a_tournament_without_a_partner_gives_you_a_bot_partner() -> None:
    """建了比赛却报不了名: signup needs a partner, so the create view lends you one."""
    user = auth_models.User.objects.create_user("lonely_host", password="x")
    host = app.models.Player.objects.create(user=user)

    client = Client()
    client.force_login(user)
    response = client.post(
        reverse("app:new-tournament"),
        {"name": "自己开的", "boards": 1, "first_board": 1, "deadline_minutes": 60},
    )

    assert response.status_code in (302, 303), response.content[:200]
    host.refresh_from_db()
    assert host.partner is not None
    assert host.partner.synthetic, "the stand-in partner should be a bot"

    # And now signing up actually works, which is the point of lending them one.
    tournament = app.models.Tournament.objects.get(created_by=host)
    tournament.sign_up_player_and_partner(host)
    assert app.models.TournamentSignup.objects.filter(tournament=tournament).count() == 2
