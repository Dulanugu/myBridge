"""聊天记录的小 JSON 接口。

页面本身用 SSE 收新消息、用 `chat-partial.html` 渲染；这里只是给不方便直接读
HTML 的客户端（或者以后想做独立聊天面板的前端）一个稳定的读接口。
发送仍然走原来的 POST，不在这里重复实现。
"""

from __future__ import annotations

from django.http import Http404, JsonResponse

import app.models
from app.views.misc import logged_in_as_player_required

MAX_MESSAGES = 50


def _serialize(message: app.models.Message, *, viewer: app.models.Player) -> dict:
    return {
        "id": message.pk,
        "from": message.from_player.name if message.from_player is not None else None,
        "from_pk": message.from_player_id,
        "message": message.message,
        "timestamp": message.timestamp.isoformat(),
        "mine": message.from_player_id == viewer.pk,
    }


@logged_in_as_player_required(redirect=False)
def lobby_messages_view(request) -> JsonResponse:
    """大厅里的公开消息，最新的在后。"""
    viewer = request.user.player
    assert viewer is not None

    messages = app.models.Message.objects.get_for_lobby().select_related("from_player")
    recent = list(messages.order_by("-timestamp")[:MAX_MESSAGES])[::-1]

    return JsonResponse(
        {"messages": [_serialize(message, viewer=viewer) for message in recent]}
    )


@logged_in_as_player_required(redirect=False)
def player_messages_view(request, pk: int) -> JsonResponse:
    """我和某位牌手的私聊，最新的在后。"""
    viewer = request.user.player
    assert viewer is not None

    try:
        other = app.models.Player.objects.get(pk=pk)
    except app.models.Player.DoesNotExist:
        raise Http404("没有这位牌手。") from None

    messages = app.models.Message.objects.get_for_player_pair(viewer, other).select_related(
        "from_player"
    )
    recent = list(messages.order_by("-timestamp")[:MAX_MESSAGES])[::-1]

    return JsonResponse(
        {
            "with": {"pk": other.pk, "name": other.name},
            "messages": [_serialize(message, viewer=viewer) for message in recent],
        }
    )
