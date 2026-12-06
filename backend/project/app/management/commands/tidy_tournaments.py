"""清理没人打的比赛、卡住的座位、空闲机器人。

时钟每 ≤30 秒自己也会做这三件事（`advance_expired_tournaments`），这个命令是给人
手动跑、或者排障时先看一眼用的。
"""

import app.models
from app.models.tournament import (
    close_forgotten_tournaments,
    release_idle_robot_pairs,
    release_stale_seat_pointers,
)
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "收尾没人打的比赛、放开卡住的座位、拆开不再需要凑数的机器人搭档对"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="只报告会做什么，不改数据",
        )

    def handle(self, *args, **options):
        if options["dry_run"]:
            self._report()
            return

        closed = close_forgotten_tournaments()
        unseated = release_stale_seat_pointers()
        dissolved = release_idle_robot_pairs()

        self.stdout.write(
            self.style.SUCCESS(
                f"结束比赛 {closed['completed']} 场、删掉空壳 {closed['deleted']} 场、"
                f"放开座位 {unseated} 个、拆开机器人搭档 {dissolved} 对"
            )
        )

    def _report(self) -> None:
        from django.db.models import Q

        finished = []
        empty = []
        still_playing = []

        for tour in app.models.Tournament.objects.incompletes().order_by("pk"):
            hands = tour.hands()
            if hands.filter(is_complete=False, abandoned_because__isnull=True).exists():
                still_playing.append(tour)
            elif hands.exists():
                finished.append(tour)
            else:
                empty.append(tour)

        stuck = app.models.Player.objects.filter(current_hand__isnull=False).filter(
            Q(current_hand__is_complete=True) | Q(current_hand__abandoned_because__isnull=False)
        )
        robot_pairs = app.models.Player.objects.filter(
            synthetic=True, partner__synthetic=True, current_hand__isnull=True
        )

        self.stdout.write(f"还在打（不动）：{len(still_playing)} 场")
        for tour in still_playing:
            self.stdout.write(f"  {tour}")
        self.stdout.write(f"牌都结束了但没结算：{len(finished)} 场")
        for tour in finished:
            self.stdout.write(f"  {tour}")
        self.stdout.write(f"一副没发的空壳：{len(empty)} 场")
        for tour in empty:
            self.stdout.write(f"  {tour}")
        self.stdout.write(f"座位指着已结束的牌：{stuck.count()} 个")
        self.stdout.write(f"没在用的机器人搭档对：{robot_pairs.count() // 2} 对")
        self.stdout.write("（去掉 --dry-run 就真的做。）")
