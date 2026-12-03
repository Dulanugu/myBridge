import logging
import os

from .base_settings import *  # noqa
from .base_settings import INSTALLED_APPS, INTERNAL_IPS, LOGGING, MIDDLEWARE, TEMPLATES

# TODO -- generalize this.
# This value is just what I observed while running under Docker; I don't yet have any way of ensuring it's always valid.
INTERNAL_IPS.append("192.168.97.1")

# https://docs.djangoproject.com/en/5.0/topics/templates/#django.template.backends.django.DjangoTemplates says
#   'debug': ... defaults to the value of the DEBUG setting.
# but that seems not to be the case, so we set it explicitly to avoid an exception from coverage
#   django_coverage_plugin.plugin.DjangoTemplatePluginException: Template debugging must be enabled in settings.
TEMPLATES[0]["OPTIONS"]["debug"] = True  # type: ignore
DEBUG = True

# base_settings marks these Secure, correctly, for prod_settings (served over real HTTPS
# via Caddy). Here they'd be actively harmful instead of just unnecessary: a browser
# exempts "localhost" from the Secure-requires-HTTPS rule, but a real HTTP client (like
# app/reference_client.py's `requests`-based BridgeClient, which is what a real bot
# uses, and what docker-compose's ai-bot service talks to django with over plain
# http://django:9000) does not get that exemption, and does not have a "localhost"
# hostname to exempt in the first place. Without this override, login succeeds (the
# Set-Cookie header itself always transmits fine), but the client -- correctly -- never
# sends the Secure cookie back on later requests, so every subsequent call looks
# anonymous and gets a 403. test_settings.py already makes the identical override, which
# is why the API's own tests never surfaced this.
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

if os.environ.get("PYINSTRUMENT", "").lower().startswith("t"):
    INSTALLED_APPS.remove("debug_toolbar")
    MIDDLEWARE.remove("debug_toolbar.middleware.DebugToolbarMiddleware")
    MIDDLEWARE = ["pyinstrument.middleware.ProfilerMiddleware"] + MIDDLEWARE

INSTALLED_APPS.append("django_browser_reload")
# INSTALLED_APPS.append("django_watchfiles")  # Temporarily disabled due to Django 6.0 compatibility issue
MIDDLEWARE.append("django_browser_reload.middleware.BrowserReloadMiddleware")

LOGGING["loggers"]["django.channels.server"]["level"] = logging.WARNING  # type: ignore  [index]
LOGGING["loggers"]["django_eventstream"] = {"handlers": ["console"], "level": "DEBUG"}  # type: ignore  [index]
LOGGING["root"]["level"] = "DEBUG"  # type: ignore  [index]

# See notes in prod_settings
DEPLOYMENT_ENVIRONMENT = "development"

# Allow requests from the Flutter dev server
CORS_ALLOWED_ORIGIN_REGEXES = [
    r"^http://localhost:\d+$",
    r"^http://127\.0\.0\.1:\d+$",
]

# --- 局域网 / 隧道联机 ---------------------------------------------------------
# base_settings 的 ALLOWED_HOSTS 只有 localhost 和上游作者自己的域名。用局域网 IP
# （http://192.168.x.x:9000）或 frp 隧道（http://xxx.natfrp.cloud:34567）访问时，
# Host 头对不上，Django 会直接回 400 Bad Request。
#
# 开发环境放开 Host 校验；登录这类 POST 还要求浏览器 Origin 在白名单里，因此
# CSRF_TRUSTED_ORIGINS 从环境变量读，逗号分隔，例如：
#   CSRF_TRUSTED_ORIGINS=http://abc.natfrp.cloud:34567,http://192.168.1.10:9000
# 注意要带协议和端口（http 的 80 / https 的 443 可省略）。
# prod_settings 不受影响：对外部署时仍按真实域名收紧。
ALLOWED_HOSTS = ["*"]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
