from django.contrib import auth
from django.test import Client
from django.urls import reverse

import app.models
from app.models import Player, Tournament


def _staff_without_player(username: str) -> auth.models.User:
    return auth.models.User.objects.create_user(
        username=username, password=".", is_staff=True
    )


def test_a_staff_account_can_create_a_tournament(db: None) -> None:
    """Admins manage events; they do not need a seat of their own to make one."""
    admin = _staff_without_player("tournament_admin")
    assert not Player.objects.filter(user=admin).exists()

    client = Client()
    client.force_login(admin)
    response = client.post(
        reverse("app:new-tournament"),
        {
            "name": "管理员建的比赛",
            "boards": "4",
            "first_board": "1",
            "deadline_minutes": "60",
        },
    )
    assert response.status_code == 302
    tournament = Tournament.objects.get(name="管理员建的比赛")
    assert tournament.boards_per_round_per_table == 4
    assert tournament.created_by is None


def test_a_staff_account_can_watch_a_live_hand_with_every_card_visible(
    db: None,
) -> None:
    from .testutils import create_a_tournament

    tournament = create_a_tournament(
        stage="playing", num_pairs=4, boards_per_round_per_table=1
    )
    hand = tournament.hands().first()
    assert hand is not None

    admin = _staff_without_player("spectator_admin")
    client = Client()
    client.force_login(admin)

    response = client.get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'class="hand--hidden"' not in content
