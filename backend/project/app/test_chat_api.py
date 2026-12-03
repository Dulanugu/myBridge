"""聊天读接口：大厅公开消息、两人私聊，权限只到该看的人。"""

from __future__ import annotations

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse

from app.models import Message, Player


def _human(name: str) -> Player:
    return Player.objects.create(user=auth_models.User.objects.create_user(name))


def _client_for(player: Player) -> Client:
    c = Client()
    c.force_login(player.user)
    return c


@pytest.mark.django_db
def test_anonymous_callers_get_a_403() -> None:
    assert Client().get(reverse("app:chat-api-lobby")).status_code == 403


@pytest.mark.django_db
def test_lobby_messages_come_back_oldest_first() -> None:
    alice = _human("alice")
    Message.create_lobby_message(from_player=alice, message="第一句")
    Message.create_lobby_message(from_player=alice, message="第二句")

    payload = _client_for(alice).get(reverse("app:chat-api-lobby")).json()

    assert [m["message"] for m in payload["messages"]] == ["第一句", "第二句"]
    assert payload["messages"][0]["from"] == "alice"
    assert payload["messages"][0]["mine"] is True


@pytest.mark.django_db
def test_a_private_conversation_only_shows_its_two_participants() -> None:
    alice = _human("alice")
    bob = _human("bob")
    carol = _human("carol")

    Message.create_player_message(from_player=alice, message="only bob", recipient=bob)
    Message.create_player_message(from_player=bob, message="hi alice", recipient=alice)
    Message.create_player_message(from_player=alice, message="not for carol", recipient=carol)

    url = reverse("app:chat-api-player", kwargs={"pk": bob.pk})
    payload = _client_for(alice).get(url).json()

    assert [m["message"] for m in payload["messages"]] == ["only bob", "hi alice"]
    assert payload["with"]["name"] == "bob"
    assert [m["mine"] for m in payload["messages"]] == [True, False]


@pytest.mark.django_db
def test_an_unknown_player_is_a_404() -> None:
    alice = _human("alice")
    response = _client_for(alice).get(
        reverse("app:chat-api-player", kwargs={"pk": 999999})
    )
    assert response.status_code == 404
