import base64
import binascii
import logging
from typing import cast

from django.contrib.auth import authenticate, login
from django.http import HttpRequest, HttpResponse, JsonResponse

from app.models.utils import UserMitPlaya
from app.views import Forbid

logger = logging.getLogger(__name__)


def json_response(user: UserMitPlaya, comment: str) -> HttpResponse:
    player = getattr(user, "player", None)
    if player is None:
        return Forbid("这个账号没有牌手身份，不能用选手 API。", content_type="application/json")

    data = {"player-name": user.username, "player_pk": player.pk, "comment": comment}

    current_hand = player.current_hand
    if current_hand is not None:
        data["hand_pk"] = current_hand.pk

    return JsonResponse(data)


# The API clients' way in: HTTP Basic auth with a username and that user's password, in
# exchange for a session cookie.  (Humans log in through allauth, at /accounts/login/.)
def login_view(request: HttpRequest) -> HttpResponse:
    user = getattr(request, "user", None)

    if user and user.is_authenticated:
        msg = f"{user.username} is already authenticated -- welcome"
        logger.info(msg)
        return json_response(user, msg)

    if (auth_header := request.headers.get("Authorization")) is None:
        msg = "No Authorization header attached to my request!  Begone!"
        logger.info(msg)
        return Forbid(msg)

    logger.info("Maybe the auth header has a clue")

    try:
        auth_flavor, b64_stuff = auth_header.split(" ", maxsplit=1)
    except ValueError as e:
        msg = f"Something about {e}"
        logger.info(msg)
        return Forbid(msg)

    if auth_flavor != "Basic":
        msg = f"I don't do {auth_flavor} authorization, sorry dude"
        logger.info(msg)
        return Forbid(msg)

    try:
        decoded = base64.b64decode(b64_stuff.encode()).decode()
    except binascii.Error as e:
        msg = f"{e}, sorry"
        logger.info(msg)
        return Forbid(msg)

    try:
        username, password = decoded.split(":", maxsplit=1)
    except ValueError as e:
        msg = f"{e}, sorry"
        logger.info(msg)
        return Forbid(msg)

    if (user := authenticate(username=username, password=password)) is None:
        msg = f"{username=} with that password just doesn't cut it, sorry"
        logger.info(msg)
        return Forbid(msg, content_type="application/json")

    msg = f"{user=} used the right password. Splendid."
    logger.info(msg)
    try:
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    except Exception as e:
        msg = f"Bummer -- logging in {user} got us {e}"
        logger.warning(msg)
        return Forbid(msg)

    logger.debug(f"Just logged in {user.username}")
    return json_response(cast(UserMitPlaya, user), msg)
