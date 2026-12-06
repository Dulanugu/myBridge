from django.urls import path

from .views import (
    guide_view,
    home_view,
    lobby,
    login,
    player,
    practice_view,
    robots_dot_txt,
    signup_view,
    table,
)
from .views.board import (
    board_archive_view,
    board_manage_view,
)
from .views.console import (
    console_create_user_view,
    console_retire_idle_robots_view,
    console_retire_robot_view,
    console_set_password_view,
    console_split_view,
    console_tidy_view,
    console_toggle_director_view,
    console_unseat_view,
    console_view,
)
from .views.feeds import CompletedTournamentsFeed
from .views.hand import (
    HandListView,
    HandsByTableAndBoardGroupView,
    hand_claim_respond_view,
    hand_claim_view,
    hand_dispatch_view,
    hand_leave_view,
    hand_live_view,
    hand_seats_view,
    hand_serialized_view,
    hand_swap_seats_view,
    hand_xscript_updates_view,
    open_access_toggle_view,
)
from .views.pbn import hand_pbn_view, import_pbn_view, tournament_pbn_view
from .views.pwa import manifest_view, service_worker_view
from .views.rooms import (
    room_again_view,
    room_boards_view,
    room_bot_view,
    room_create_view,
    room_join_view,
    room_leave_view,
    room_seat_view,
    room_start_view,
    room_state_view,
    room_view,
)
from .views.teaching import lesson_detail_view, lesson_list_view
from .views.tournament import (
    director_adjust_view,
    director_dashboard_view,
    director_kibitz_delay_view,
    director_pause_view,
    director_resume_view,
    new_tournament_view,
    tournament_delete_view,
    tournament_list_view,
    tournament_seat_view,
    tournament_signup_view,
    tournament_start_view,
    tournament_state_view,
    tournament_view,
)

app_name = "app"

urlpatterns = [
    path("", home_view, name="home"),
    path("guide/", guide_view, name="guide"),
    path("practice/", practice_view, name="practice"),
    path("board/", board_manage_view, name="board-list"),
    path("board/<int:pk>/", board_archive_view, name="board-archive"),
    path("call/", table.details.call_post_view, name="call-post"),
    path("hand/", HandListView.as_view(), name="hand-list"),
    path(
        "hand/<int:tournament_pk>/<int:table_display_number>/<str:board_group>/",
        HandsByTableAndBoardGroupView.as_view(),
        name="hands-by-table-and-board-group",
    ),
    path("hand/<int:pk>/", hand_dispatch_view, name="hand-dispatch"),
    path("hand/<int:pk>/leave/", hand_leave_view, name="hand-leave"),
    path("hand/<int:pk>/live/", hand_live_view, name="hand-live"),
    path("hand/<int:pk>/director/seats/", hand_seats_view, name="hand-seats"),
    path("hand/<int:pk>/swap-seats/", hand_swap_seats_view, name="hand-swap-seats"),
    path("hand/<int:pk>/claim/", hand_claim_view, name="hand-claim"),
    path("hand/<int:pk>/claim/respond/", hand_claim_respond_view, name="hand-claim-respond"),
    path("hand/<int:pk>/pbn/", hand_pbn_view, name="hand-pbn"),
    path(
        "hand/<int:pk>/updates/<int:calls>/<int:plays>/",
        hand_xscript_updates_view,
        name="hand-xscript-updates",
    ),
    path("serialized/hand/<int:pk>/", hand_serialized_view, name="serialized-hand-detail"),
    path("hand/<hand_pk>/open-access-toggle/", open_access_toggle_view, name="open-access-toggle"),
    path("lobby/", lobby.lobby, name="lobby"),
    path("lobby/my-rooms/", lobby.lobby_my_rooms_view, name="lobby-my-rooms"),
    path(
        "lobby/open-tournaments/",
        lobby.lobby_open_tournaments_view,
        name="lobby-open-tournaments",
    ),
    path("lobby/hands/", lobby.lobby_hands_view, name="lobby-hands"),
    path("learn/", lesson_list_view, name="learn"),
    path("learn/<str:slug>/", lesson_detail_view, name="lesson"),
    path("rooms/new/", room_create_view, name="room-create"),
    path("rooms/join/", room_join_view, name="room-join"),
    path("room/<str:code>/", room_view, name="room"),
    path("room/<str:code>/bot/<str:seat>/", room_bot_view, name="room-bot"),
    path("room/<str:code>/boards/", room_boards_view, name="room-boards"),
    path("room/<str:code>/start/", room_start_view, name="room-start"),
    path("room/<str:code>/leave/", room_leave_view, name="room-leave"),
    path("room/<str:code>/seat/<str:seat>/", room_seat_view, name="room-seat"),
    path("room/<str:code>/state/", room_state_view, name="room-state"),
    path("room/<str:code>/again/", room_again_view, name="room-again"),
    path("login/", login.login_view, name="login"),
    path("play/", table.details.play_post_view, name="play-post"),
    path("table/", table.details.sekrit_test_forms_view, name="sekrit-test-forms"),
    path("player/", player.player_detail_view, name="player"),
    path(
        "player/create-synthetic-partner",
        player.player_create_synthetic_partner_view,
        name="player-create-synthetic-partner",
    ),
    path("player/<int:pk>/", player.player_detail_view, name="player"),
    path("player/<int:pk>/stats/", player.player_stats_view, name="player-stats"),
    path(
        "player/<int:pk>/bot-checkbox-toggle/", player.bot_checkbox_view, name="bot-checkbox-toggle"
    ),
    path(
        "player-by-name-or-pk/<str:name_or_pk>/",
        player.by_name_or_pk_view,
        name="player-by-name-or-pk",
    ),
    path("players/", player.PlayerListView.as_view(), name="players"),
    # 管理台：只有管理员（User.is_staff）能进；裁判权限在页面里发。
    path("console/", console_view, name="console"),
    path(
        "console/player/<int:pk>/director/",
        console_toggle_director_view,
        name="console-toggle-director",
    ),
    path("console/player/<int:pk>/unseat/", console_unseat_view, name="console-unseat"),
    path("console/player/<int:pk>/split/", console_split_view, name="console-split"),
    path("console/player/<int:pk>/retire/", console_retire_robot_view, name="console-retire-robot"),
    path(
        "console/player/<int:pk>/password/",
        console_set_password_view,
        name="console-set-password",
    ),
    path("console/user/create/", console_create_user_view, name="console-create-user"),
    path("console/tidy/", console_tidy_view, name="console-tidy"),
    path(
        "console/robots/retire-idle/",
        console_retire_idle_robots_view,
        name="console-retire-idle-robots",
    ),
    path("robots.txt", robots_dot_txt, name="robots.txt"),
    # Both PWA files must sit at the root, not under STATIC_URL: a Service Worker only
    # controls pages below its own URL, and the manifest's scope is resolved against the
    # manifest URL.  See app/views/pwa.py.
    path("manifest.webmanifest", manifest_view, name="manifest"),
    path("sw.js", service_worker_view, name="service-worker"),
    path("send_lobby_message/", lobby.send_lobby_message, name="send_lobby_message"),

    path("signup/", signup_view, name="signup"),
    path("tournaments.rss/", CompletedTournamentsFeed(), name="tournaments-rss"),
    path("tournament/", tournament_list_view, name="tournament-list"),
    path("tournament/<int:pk>/", tournament_view, name="tournament"),
    path(
        "tournament/<int:pk>/seat/<str:seat>/",
        tournament_seat_view,
        name="tournament-seat",
    ),
    path("tournament/signup/<int:pk>/", tournament_signup_view, name="tournament-signup"),
    path("tournament/<int:pk>/state/", tournament_state_view, name="tournament-state"),
    path("tournament/<int:pk>/delete/", tournament_delete_view, name="tournament-delete"),
    path("tournament/new/", new_tournament_view, name="new-tournament"),
    path(
        "tournament/<int:pk>/start/",
        tournament_start_view,
        name="tournament-start",
    ),
    path(
        "tournament/<int:pk>/director/",
        director_dashboard_view,
        name="director-dashboard",
    ),
    path(
        "tournament/<int:pk>/director/pause/",
        director_pause_view,
        name="director-pause",
    ),
    path(
        "tournament/<int:pk>/director/resume/",
        director_resume_view,
        name="director-resume",
    ),
    path(
        "tournament/<int:pk>/director/kibitz-delay/",
        director_kibitz_delay_view,
        name="director-kibitz-delay",
    ),
    path("hand/<int:pk>/director/adjust/", director_adjust_view, name="director-adjust"),
    path("tournament/<int:pk>/pbn/", tournament_pbn_view, name="tournament-pbn"),
    path(
        "tournament/<int:pk>/director/import-pbn/",
        import_pbn_view,
        name="director-import-pbn",
    ),
]
