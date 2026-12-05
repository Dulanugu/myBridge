"""One-shot version of the clock's stale-seat sweep.

`tournament_clock` runs this every half minute, but a deployment that has been sitting
in a half-played hand since before the sweep existed needs it once, by hand:

    just manage abandon_stale_hands

It abandons every hand nobody has touched for `app.models.hand.STALE_HAND_AFTER` and
frees the four seats each one was holding.  Nothing else changes: the tournament keeps
running, and the pair whose table died gets the same "boards this table will not play"
credit as if somebody had clicked the leave button.
"""

import app.models
from app.models.hand import STALE_HAND_AFTER, attribute_names
from app.models.tournament import abandon_stale_hands
from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = "Abandon hands nobody has touched for a long time, and free their seats."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="只报告有多少副牌会被清掉，不改数据",
        )

    def handle(self, *_args, **options) -> None:
        if options["dry_run"]:
            cutoff = timezone.now() - STALE_HAND_AFTER
            stale = app.models.Hand.objects.filter(
                is_complete=False,
                abandoned_because__isnull=True,
                last_action_time__lt=cutoff,
            ).select_related(*attribute_names)
            self.stdout.write(f"会作废 {stale.count()} 副牌（超过 {STALE_HAND_AFTER} 没动过）")
            for hand in stale:
                seats = [getattr(hand, direction) for direction in attribute_names]
                names = [p.name if p is not None else None for p in seats]
                self.stdout.write(f"  {hand}  seats={names}")
            return

        count = abandon_stale_hands()
        self.stdout.write(self.style.SUCCESS(f"作废了 {count} 副没人动的牌，座位已释放。"))