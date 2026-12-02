# 部署

> 目标：一条命令在本地（或内网服务器）把服务跑起来。

## 前置条件

| 项 | 要求 |
|---|---|
| Docker Desktop | 已安装并运行（Windows 用 WSL2 后端） |
| Compose | v2 以上（`docker compose version` 能打出来即可） |
| 网络 | **构建镜像时**要能访问 `gitlab.com`（拉 `bridge` 库）和 `github.com` |
| 磁盘 | 约 5 GB（Python 镜像 + 编译好的 DDS + 数据卷） |

## 一键启动

```powershell
git clone git@github.com:Dulanugu/myBridge.git
cd myBridge
.\start.ps1
```

脚本会：检查 Docker → 没有 `backend\.env` 就自动生成（含随机 `SECRET_KEY`）→
构建镜像 → 起容器 → 等 9000 端口 → 打印地址。

打开 <http://localhost:9000>。

### 手动启动（等价）

```powershell
copy backend\.env.example backend\.env     # 把 DJANGO_SECRET_KEY 改成随机 50 位
cd backend
docker compose up -d --build
```

> 首次构建 5–10 分钟（要编译 DDS）。改了模板/静态文件用 `docker compose restart django`；
> **改了 Python 代码要重新 build**（源码没有挂载进容器）。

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
| `uv sync` 报 `Failed to connect to gitlab.com port 443` | 容器 DNS 把 `gitlab.com` 解析成 `::1` | 构建时传 `HTTPS_PROXY=http://http.docker.internal:3128`（`start.ps1` 已处理） |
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
