from app.caddy_allowlist import ALLOWLIST_FILE, caddy_snippet
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Regenerate caddy/allowed-paths.caddy from Django's URL configuration."

    def handle(self, *_args, **_options) -> None:
        ALLOWLIST_FILE.write_text(caddy_snippet())
        self.stdout.write(f"wrote {ALLOWLIST_FILE}")
