from django.contrib import auth
from django.template.response import TemplateResponse
from django.test import Client, RequestFactory
from django.urls import reverse

import app.models
import app.views.board
from app.models import Board, Player, PreDealtBoard, Tournament


def _make_user(
    username: str, *, staff: bool, password: str, director: bool = False
) -> Player:
    user = auth.models.User.objects.create_user(
        username=username, password=password, is_staff=staff
    )
    return Player.objects.create(user=user, is_director=director)


def test_the_board_page_is_for_admins_and_directors(
    db: None, everybodys_password: str
) -> None:
    regular = _make_user("regular", staff=False, password=everybodys_password)
    client = Client()
    client.force_login(regular.user)
    assert client.get(reverse("app:board-list")).status_code == 403

    request = RequestFactory().get("/board/")
    request.user = regular.user
    assert app.views.board.board_manage_view(request).status_code == 403

    director = _make_user(
        "referee", staff=False, password=everybodys_password, director=True
    )
    client.force_login(director.user)
    assert client.get(reverse("app:board-list")).status_code == 200

    admin = _make_user("boss", staff=True, password=everybodys_password)
    client.force_login(admin.user)
    assert client.get(reverse("app:board-list")).status_code == 200


def test_a_director_can_generate_and_delete_boards(
    db: None, everybodys_password: str
) -> None:
    director = _make_user(
        "referee2", staff=False, password=everybodys_password, director=True
    )
    client = Client()
    client.force_login(director.user)

    response = client.post(reverse("app:board-list"), {"action": "generate", "count": "2"})
    assert response.status_code == 302
    assert PreDealtBoard.objects.count() == 2

    board = PreDealtBoard.objects.get(number=1)
    response = client.post(
        reverse("app:board-list"), {"action": "delete", "pk": str(board.pk)}
    )
    assert response.status_code == 302
    assert PreDealtBoard.objects.count() == 1


def test_an_admin_can_generate_and_delete_boards(
    db: None, everybodys_password: str
) -> None:
    admin = _make_user("boss", staff=True, password=everybodys_password)
    client = Client()
    client.force_login(admin.user)

    response = client.get(reverse("app:board-list"))
    assert response.status_code == 200
    assert isinstance(response, TemplateResponse) or response.status_code == 200

    assert not PreDealtBoard.objects.exists()
    response = client.post(reverse("app:board-list"), {"action": "generate", "count": "3"})
    assert response.status_code == 302
    boards = list(PreDealtBoard.objects.order_by("number"))
    assert [b.number for b in boards] == [1, 2, 3]
    for board in boards:
        assert len(board.north_cards) == len(board.east_cards) == 26

    page = client.get(reverse("app:board-list"))
    content = page.content.decode()
    for board in boards:
        assert f">{board.number}<" in content or board.north_text in content

    response = client.post(
        reverse("app:board-list"), {"action": "delete", "pk": str(boards[0].pk)}
    )
    assert response.status_code == 302
    assert not PreDealtBoard.objects.filter(pk=boards[0].pk).exists()


def test_a_tournament_uses_the_pre_dealt_board(db: None) -> None:
    tournament = Tournament.objects.create()
    pre_dealt = PreDealtBoard.objects.generate(1)[0]
    assert pre_dealt.number == 1

    board, _ = Board.objects.get_or_create_from_display_number(
        display_number=1, tournament=tournament, group="A"
    )
    assert board.north_cards == pre_dealt.north_cards
    assert board.dealer == pre_dealt.dealer
    assert board.ns_vulnerable == pre_dealt.ns_vulnerable


def test_an_admin_can_delete_a_tournament_with_hands(
    db: None, everybodys_password: str
) -> None:
    from .testutils import create_a_tournament

    tournament = create_a_tournament(stage="playing", boards_per_round_per_table=1)
    assert tournament.hands().exists()

    admin = _make_user("admin2", staff=True, password=everybodys_password)
    player_pks = set(Player.objects.values_list("pk", flat=True))
    client = Client()
    client.force_login(admin.user)

    response = client.post(
        reverse("app:tournament-delete", kwargs={"pk": tournament.pk})
    )
    assert response.status_code == 302
    assert not Tournament.objects.filter(pk=tournament.pk).exists()

    # Deleting the event takes its hands, but never the people who were at them.
    assert set(Player.objects.values_list("pk", flat=True)) == player_pks
    assert not Player.objects.filter(current_hand__isnull=False).exists()


def test_deleting_a_pool_board_renumbers_the_rest(db: None, everybodys_password: str) -> None:
    admin = _make_user("boss3", staff=True, password=everybodys_password)
    client = Client()
    client.force_login(admin.user)

    PreDealtBoard.objects.generate(4)
    client.post(
        reverse("app:board-list"),
        {"action": "delete", "pk": str(PreDealtBoard.objects.get(number=2).pk)},
    )
    assert list(PreDealtBoard.objects.values_list("number", flat=True)) == [1, 2, 3]


def test_creating_a_tournament_refuses_a_board_number_the_pool_lacks(
    db: None, everybodys_password: str
) -> None:
    player = _make_user("maker4", staff=False, password=everybodys_password)
    client = Client()
    client.force_login(player.user)

    PreDealtBoard.objects.generate(2)  # pool is 1..2
    response = client.post(
        reverse("app:new-tournament"),
        {"name": "缺牌", "boards": "4", "first_board": "1", "deadline_minutes": "60"},
    )
    assert response.status_code == 200  # re-rendered with an error
    assert "牌副库目前只有" in response.content.decode()
    assert not Tournament.objects.filter(name="缺牌").exists()


def test_a_tournament_keeps_the_deals_it_was_created_with(
    db: None, everybodys_password: str
) -> None:
    player = _make_user("maker5", staff=False, password=everybodys_password)
    client = Client()
    client.force_login(player.user)

    PreDealtBoard.objects.generate(4)
    original = {
        board.number: board.north_cards for board in PreDealtBoard.objects.all()
    }
    response = client.post(
        reverse("app:new-tournament"),
        {"name": "冻结测试", "boards": "4", "first_board": "1", "deadline_minutes": "60"},
    )
    assert response.status_code == 302
    tournament = Tournament.objects.get(name="冻结测试")
    assert tournament.board_deals is not None

    # Editing the pool afterwards must not disturb this event.
    first = PreDealtBoard.objects.get(number=1)
    first.delete()
    PreDealtBoard.objects.renumber()

    board, _ = Board.objects.get_or_create_from_display_number(
        display_number=1, tournament=tournament, group="A"
    )
    assert board.north_cards == original[1]
