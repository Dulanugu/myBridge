# Upgrades we will be forced into, and when

Some of this stack we can upgrade whenever we feel like it, and some of it will stop
receiving security fixes on a date somebody else has already chosen. This document lists
the second kind: the components whose versions we pin on purpose, with the date each one
goes unsupported, how much work the upgrade is, and where the upstream instructions live.

I surveyed this on 2026-11-27, and every date below is what the upstream pages said on
that day. The dates are the vendors' promises, so re-check them before relying on one that
is more than a few months old. Nothing in the table is overdue today, and the soonest
deadline is Django's, in April 2027.

"Act by" is my own judgement, not a vendor date: it is when I think we should start, which
is earlier than the deadline by roughly as long as the upgrade looks likely to take.

## The timetable

Dated rows first, soonest first; the ones with no fixed date follow.

| Unsupported on | Act by | Component | Pinned where | Now at | Go to | Effort | Upstream upgrade docs |
|---|---|---|---|---|---|---|---|
| **2027-04-30** mainstream, **2027-12-31** security | 2027-05 | Django 6.1 | `pyproject.toml`, `django==6.*` | 6.1.3 | 6.2 LTS (April 2027) | Moderate | [How to upgrade Django](https://docs.djangoproject.com/en/stable/howto/upgrade-version/), [supported versions](https://www.djangoproject.com/download/) |
| **2028-08-09** (Debian security support; LTS to 2030-06-30) | 2028-02 | Debian 13 "trixie", the Docker base image | `Dockerfile`, `python:${PYTHON_VERSION}-trixie` and `-slim-trixie` | 13 | Debian 14, once the Python images publish it | Small | [Debian release notes, upgrading chapter](https://www.debian.org/releases/trixie/release-notes/upgrading.en.html) |
| **2029-05-31** (ESM to 2034-04-25) | 2028-09 | Ubuntu 24.04 LTS on the Hetzner hosts | not in this repository; see `docs/README.ubuntu-hetz.setup.md` | 24.04.5 | 26.04 LTS (already released, 2026-04-23) | Moderate | [Ubuntu server, upgrade your release](https://ubuntu.com/server/docs/how-to/software/upgrade-your-release/) |
| **2029-11-08** | 2029-02 | PostgreSQL 17 | `docker-compose.yaml`, image digest | 17.11 | 18 (EOL 2030-11-14) or 19 (EOL 2031-11-19) | **Largest** | [pg_upgrade](https://www.postgresql.org/docs/current/pgupgrade.html), [PostgreSQL 19 release notes, "Migration to Version 19"](https://www.postgresql.org/docs/19/release-19.html), [versioning policy](https://www.postgresql.org/support/versioning) |
| **no fixed date**: a new minor series roughly quarterly, a new major yearly | when 8.12 leaves active support, likely February 2027 | Redis | `docker-compose.yaml`, image digest | 8.12.0 | the next minor series | Trivial | [Redis releases](https://github.com/redis/redis/releases) |
| **no fixed date**: the last two releases are supported; 1.8.0-rc1 exists today | when 1.8 goes stable | CrowdSec | `crowdsec/Dockerfile`, `FROM crowdsecurity/crowdsec:v1.7.8` | 1.7.8 | 1.8.x | Small | [CrowdSec releases](https://github.com/crowdsecurity/crowdsec/releases), [Docker image docs](https://hub.docker.com/r/crowdsecurity/crowdsec) |
| **no fixed date**: only the newest release is supported | n/a, a rebuild tracks it | Caddy | `caddy/Dockerfile`, `FROM caddy:2-alpine` | 2.11.x | whatever `caddy:2` points at | None today | [Caddy releases](https://github.com/caddyserver/caddy/releases) |
| **no fixed date**: we track `latest` | n/a, a rebuild tracks it | Grafana, Prometheus | `grafana/Dockerfile`, `prometheus/Dockerfile`, both `:latest` | Grafana 13.3, Prometheus 3.16 | whatever `latest` points at | None today, but see below | [Grafana upgrade](https://grafana.com/docs/grafana/latest/upgrade-guide/), [Prometheus release notes](https://github.com/prometheus/prometheus/releases) |

Python is deliberately absent from that table; see "Python has no deadline" below.

Three of those "upstream docs" cells are release notes rather than upgrade guides, and
that is not laziness on my part: Redis, CrowdSec and Caddy publish no major-version
upgrade procedure for the container case, because there is nothing to procedure. You pull
a newer image and restart. The release notes are what you read beforehand to find out what
changed.

## The one that needs real planning: PostgreSQL

Everything else on the list is "change a tag, rebuild, restart". PostgreSQL is the only
component that owns data we cannot regenerate, and the official Docker image does not
upgrade a data directory in place: the image's entrypoint runs `initdb` for a new, empty
volume and otherwise starts the server it was built with, so pointing a `postgres:19`
image at a volume that 17 wrote gets you a refusal to start, not an upgrade.

That leaves two routes.

**Dump and restore**, which is nearly what our tooling already does, with one difference
that matters. `just backup` runs `pg_dump bridge` inside the running container, through
`redact-secrets.sh`, into a timestamped `.sql` file; `just prod-backup` does the same
against the `hetz-bridge` context; `just restore` drops the local volume and pipes a dump
back in through `psql`. Note that `restore` and `drop` both depend on
`die-if-not-local-docker`, so they refuse to run against anything but `orbstack` or
`default` — restoring *into* production is a manual step we have never done and should
rehearse before we need it.

The difference is that filter. `redact-secrets.sh` rewrites the Google OAuth client
secret, which lives in the database as allauth's `socialaccount_socialapp.secret`, to the
literal string `REDACTED-google-oauth-client-secret`. That is what makes a dump safe to
commit or pass around, and it is exactly wrong here: a cluster restored from such a dump
cannot complete a Google sign-in, because the token exchange presents a placeholder.
**For an upgrade, take the dump without the filter** — `pg_dump bridge` straight into a
file — since that file never has to leave the host.

Restoring a redacted dump is recoverable rather than fatal, as long as the OAuth secret
files are mounted. `setup_oauth` reconciles that row rather than merely creating it: it
compares the stored client id and secret against the files and overwrites them when they
differ, and the `django-oauth-setup` compose service runs it on every deploy, before
`django` starts. So Google sign-in stays broken from the restore until the next deploy,
which during an upgrade is immediately. Without those files the command skips the row
entirely and the placeholder stays. Nothing else in a dump is filtered: password hashes,
sessions, and the per-user tokens in `socialaccount_socialatoken` all come through
verbatim.

The database is small enough that dump and restore is almost certainly the right route,
and it sidesteps every `pg_upgrade`-specific hazard.

**`pg_upgrade`**, which rewrites the data files in place and is far faster for a large
cluster. It needs both the old and new binaries present at once, which the official image
does not give us; doing it in Docker means a one-off image carrying both. For a database
this size that is work spent to save minutes.

Either way, PostgreSQL 19's "Migration to Version 19" section lists a few
incompatibilities worth checking against our schema before the day arrives, two of which
make `pg_upgrade` refuse outright (carriage returns or line feeds in database, role or
tablespace names; `btree_gist` `inet`/`cidr` operator classes). More likely to touch us:
`max_locks_per_transaction` defaults to 128 instead of 64, JIT is off by default, MD5
password authentication now warns, and full-text search and `pg_trgm` take character
classification from the database locale provider, so upstream recommends reindexing after
the upgrade.

Because the deadline is November 2029, we have the luxury of choosing *which* version to
jump to. Going to 19 now buys until 2031-11-19; going to 18 buys until 2030-11-14. Unless
something in 19 bites us, 19 is the better target, since the work is identical and it buys
a year more.

Upgrading means bumping the digest in `docker-compose.yaml`, and the comment there already
explains why it is a digest rather than a floating tag: a floating tag lets a routine
`docker compose pull` during a deploy restart the database under the previous deploy's
still-running containers. That restart is unavoidable for a real upgrade; the point of the
digest is that it only happens when we ask for it.

## Django: the pin will quietly stop working

Django 6.1 is what `django==6.*` resolves to today, and it is not an LTS. Its mainstream
support ended 2026-08-04 — that is to say, 6.1 already gets security fixes only — and its
security support ends 2027-12-31.

Django 6.2 LTS is scheduled for April 2027, with extended support to April 2030, so taking
it buys us two and a half years instead of one. `django==6.*` will pick it up on the next
`uv lock`, so that upgrade costs only the usual work of reading release notes and fixing
deprecation warnings.

The catch is what comes after. Django's download page says 6.2 is the last release under
the current policy; from January 2028 the version format becomes `YYYY`, every feature
release gets three years of support, and releases come out each January. A specifier of
`django==6.*` cannot match `2028.x`, so once we are on 6.2 LTS the pin will sit there
looking healthy and tracking nothing. We will have to edit it by hand, and April 2030 is
the date by which that must have happened.

## The base image, and what moving it costs

`Dockerfile` builds on `python:${PYTHON_VERSION}-trixie` and runs on
`python:${PYTHON_VERSION}-slim-trixie`, which is Debian 13. Debian's security team supports
trixie until 2028-08-09, after which its LTS team takes over until 2030-06-30.

Moving to the next Debian release is a two-word edit in each stage plus a rebuild, and the
comment above the runtime stage promises the two stages are on the same release, so it has
to change with them. The reason it stays this cheap is that neither stage installs apt
packages, and the runtime stage needs only glibc, because `LDFLAGS` statically links
libstdc++ and libgcc into endplay's compiled `libdds.so`. If either of those stops being
true, re-time this row.

## Python has no deadline, but the floor is lower than you would think

The Docker images run Python 3.15.0 (`ARG PYTHON_VERSION=3.15.0` in `Dockerfile`). Python
3.15 came out on 2026-10-09 and its end of life is scheduled for October 2031, so there is
no deadline here at all — we are on the newest stable Python, and the next one, 3.16, is
not due until 2027-10-06.

What is worth noticing is that `pyproject.toml` says `requires-python = ">=3.12"`, which
is three releases below what we actually run. Python 3.12 reaches end of life in October
2028, and nothing stops somebody — a contributor, a stray virtualenv, CI on another
machine — from satisfying that specifier with an interpreter we have never tested on.
Raising the floor is not urgent and it is not forced, but it costs one line, and it would
make the metadata say what we mean.

## The ones that upgrade themselves, which is its own risk

Grafana and Prometheus are built `FROM …:latest`, and Caddy from `caddy:2-alpine` and
`caddy:2-builder`. Nothing will ever go unsupported under us, because every image rebuild
takes the newest release.

The flip side is that those components change under us on a schedule we do not control, on
whichever deploy happens to rebuild the image. Prometheus starts a new minor cycle every
six weeks and supports each one for about that long, outside its yearly LTS lines; Grafana
supports only the newest version actively, plus security fixes for the previous minor and
the last minor of the previous major. So a deploy months from now can move Grafana across
a major version with no change on our side and no warning. Nothing is broken today, and
monitoring breaking is not an outage, so I am not proposing we pin them — but if a Grafana
dashboard ever breaks for no reason we changed, this is the first thing to suspect.

## Redis is nearly free, so let us keep it current

The pinned digest is Redis 8.12.0, which reached general availability on 2026-11-22. Redis
ships a new minor series roughly quarterly and a new major yearly, and each series leaves
active support when the next one arrives, so this digest will fall behind on its own
without anybody doing anything wrong.

The reason to just keep bumping it is that Redis here holds nothing we would miss: it is
django-eventstream's pub/sub transport and the Django cache (`base_settings.py` points
`CACHES["default"]` at `redis://…`). There is no persistent volume, nothing to migrate, and
the worst case of a restart is that connected browsers reconnect their SSE streams and the
cache is cold. Bump the digest, restart, done.

One caveat for the other direction: 8.12 writes RDB format 17, which 8.10 cannot read. It
costs us nothing while we persist no Redis data, but it would make a downgrade awkward if
we ever gave Redis a volume.
