# 部署

> 目标：一条命令在本地（或内网服务器）把服务跑起来。

## 前置条件

| 项 | 要求 |
|---|---|
| Docker Desktop | 已安装并运行（Windows 用 WSL2 后端） |
| Compose | v2 以上（`docker compose version` 能打出来即可） |
| 网络 | **构建镜像时**要能访问 `gitlab.com`（拉 `bridge` 库）和 `github.com` |
| 磁盘 | 约 5 GB（Python 镜像 + 编译好的 DDS + 数据卷） |

## 启动

```powershell
git clone git@github.com:Dulanugu/myBridge.git
cd myBridge

copy backend\.env.example backend\.env     # 把 DJANGO_SECRET_KEY 改成随机 50 位
cd backend
docker compose up -d --build               # 首次 5–10 分钟（要编译 DDS）
```

打开 <http://localhost:9000>。之后重复启动只需要 `docker compose up -d`（镜像已存在）。

> 改了模板/静态文件：`docker compose restart django`；
> **改了 Python 代码要重新 build**（源码没有挂载进容器）。

## 局域网 / 隧道联机（临时）

默认配置只允许 `localhost` 访问。要让同事用**局域网 IP** 或 **frp 隧道**连进来，需要两步。

### 1. 让端口对外可达（只有局域网需要）

`docker-compose.yaml` 里默认是：

```yaml
ports:
  - "127.0.0.1:9000:9000"     # 只有本机能访问
```

改成：

```yaml
ports:
  - "9000:9000"               # 局域网可访问
```

> 走 frp 隧道的话**不用改**：frpc 跑在本机，访问 `127.0.0.1:9000` 没问题。

### 2. 告诉 Django 你的访问地址

`dev_settings.py` 已经放开 `ALLOWED_HOSTS`（`["*"]`），但登录这类 POST 还要过 CSRF：
浏览器发的 Origin 必须在白名单里。

在 `backend/.env` 里加（**要带协议和端口**）：

```ini
# 局域网
CSRF_TRUSTED_ORIGINS=http://192.168.1.10:9000

# frp 隧道（TCP 类型，地址形如 域名:远程端口）
CSRF_TRUSTED_ORIGINS=http://abc.natfrp.cloud:34567

# 多个用逗号分隔
CSRF_TRUSTED_ORIGINS=http://192.168.1.10:9000,http://abc.natfrp.cloud:34567
```

改完重建容器（环境变量在容器启动时读取）：

```powershell
cd backend
docker compose up -d        # 会重建 django
```

### 3. 访问

| 方式 | 地址 |
|---|---|
| 局域网 | `http://你的局域网IP:9000` |
| frp（TCP 隧道） | `http://frp域名:远程端口` —— **必须带端口**；不带端口访问 80/443 会被 frp 拦成 501 |

### 常见报错对照

| 现象 | 原因 | 处理 |
|---|---|---|
| `400 Bad Request` | Host 不在 `ALLOWED_HOSTS` | 确认改的是 `dev_settings.py`，且重建了镜像 |
| 登录 `403 CSRF` | Origin 不在 `CSRF_TRUSTED_ORIGINS` | 按上面填环境变量，**带端口** |
| frp 日志 `连接被拒绝` | 隧道本地端口不是 9000 | 改隧道配置并重启隧道 |
| frp 返回 `501 Not Implemented` | 用 HTTP 访问了 TCP 隧道的 80/443 | 改用 `http://域名:远程端口` |
| HTTPS 一直转圈 | TCP 隧道不做 TLS，本地是明文 | 用 HTTP 访问，或改用 HTTPS 隧道 + 本地 TLS |

> 以上都是**临时联机**手段。正式对外请用 `prod_settings` + 反向代理（Caddy）+ 域名 + 备案。

## 常用命令

```powershell
cd backend

docker compose ps                       # 容器状态
docker compose logs -f django           # 跟日志
docker compose logs --tail=50 notifier  # 实时推送不更新时先看它
docker compose restart django           # 重启 web
docker compose stop                     # 停掉，数据保留
docker compose down                     # 删容器和网络（数据卷保留）
docker compose down -v                  # 连数据一起删
docker compose exec django bash         # 进容器
docker compose exec -T django uv run --no-dev python manage.py <命令>
```

## 实测踩到的坑（Windows + Docker Desktop）

| 现象 | 原因 | 解法 |
|---|---|---|
| `uv sync` 报 `Failed to connect to gitlab.com port 443` | 容器 DNS 把 `gitlab.com` 解析成 `::1` | 构建时传 `--build-arg HTTPS_PROXY=http://http.docker.internal:3128` |
| `failed to fetch anonymous token ... dial tcp [2a03:...]` | Docker Hub 偶发走 IPv6 超时 | 先 `docker pull python:3.15.0-trixie` 预热再 build |
| `./start-daphne.sh: cannot execute: required file not found` | 文件被检出成 CRLF，shebang 变成 `/bin/bash\r` | 转成 LF 后重建镜像（本仓库已固定 LF） |
| `ports are not available: 127.0.0.1:5432` | 本机已装 PostgreSQL 占用 5432 | `docker-compose.override.yaml` 里不发布该端口 |
| `just` / `uv` 在 Windows 上没有 | 上游脚本是 bash + GNU 工具 | 绕过 `just`，一律用 `docker compose exec` |

## 当前是什么模式

用的是 `project.dev_settings`：`DEBUG=True`、`SECURE_SSL_REDIRECT` 关闭、允许 `localhost`。
**只适合本机 / 内网。** 要对外提供服务，还需要：

1. 换成 `project.prod_settings`（强制 HTTPS，否则请求会 301 到 https）；
2. 加 Caddy 反代（仓库自带 `docker-compose-caddy.yaml`，`COMPOSE_PROFILES=prod` 启用）拿证书 + 限流；
3. 域名 + ICP 备案（对外运营还涉及游戏版号）；
4. 注意 **AGPL-3.0**：对外提供网络服务时，必须向使用者提供完整源码。

## 备份

```powershell
cd backend
docker compose exec -T postgres pg_dump -U postgres bridge > backup.sql
```

比赛期间建议每天一次；恢复用 `psql < backup.sql`。
