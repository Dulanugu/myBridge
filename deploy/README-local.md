# 在 Windows + Docker Desktop 上部署 bridge-server（实测记录）

本目录已经把 https://gitlab.com/offby1/bridge-server 跑起来了：

- 镜像：`bridge-django:latest`（Django 6.1.3 + Python 3.15 + 编译好的 endplay/DDS）
- 容器：`django / postgres / redis / notifier / clock / ai-bot`（`ai-bot` 已禁用 Claude）
- 访问：<http://localhost:9000>
- 账号：`admin` / `bridge123`（开发用，见 `.env`）
- 数据：已载入 `usual_setup` fixture（4 个玩家 + 1 个进行中的比赛）

## 0. 前置条件

| 项 | 要求 |
|---|---|
| Docker Desktop | 已安装并运行（本项目用 `desktop-linux` context） |
| Compose | v2+（本机 v5.1.0） |
| 网络 | 构建时要能访问 gitlab.com（拉 `bridge` 库）和 github.com（拉 endplay fork） |
| 磁盘 | 约 5 GB（镜像 + 卷） |

> 本机 5432 端口已被本地 PostgreSQL 占用，所以 compose 里**不发布** postgres 端口，容器之间走 compose 网络。

## 1. 从零复现

```powershell
# 1) 克隆到名为 server 的目录 —— compose 的 build context 是 ".." + "./server/Dockerfile"
mkdir deploy; cd deploy
git -c http.proxy=http://127.0.0.1:7897 clone --depth 1 https://gitlab.com/offby1/bridge-server.git server
cd server

# 2) 修 CRLF：Windows 上 clone 的脚本是 CRLF，容器里会报
#    "./start-daphne.sh: cannot execute: required file not found"
```

然后把本文档附带的三个本地文件放进 `server/`：

- `.env` —— `DJANGO_SECRET_KEY` / `DJANGO_SETTINGS_MODULE=project.dev_settings` / 各 OAuth、Anthropic 占位值
- `Dockerfile.local` —— 在 builder 阶段加了 `ARG HTTP_PROXY/HTTPS_PROXY/...`
- `docker-compose.override.yaml` —— 去掉 postgres 端口映射，并把 build 指向 `Dockerfile.local`

```powershell
# 3) 构建镜像（关键：显式把 Docker Desktop 内建代理传进去，否则 uv 拉不到 gitlab.com）
docker build -f server/Dockerfile.local `
  --build-arg HTTP_PROXY=http://http.docker.internal:3128 `
  --build-arg HTTPS_PROXY=http://http.docker.internal:3128 `
  --build-arg http_proxy=http://http.docker.internal:3128 `
  --build-arg https_proxy=http://http.docker.internal:3128 `
  -t bridge-django .          # 注意：在 deploy/ 下执行，context 是 deploy/

# 4) 起栈
cd server
docker compose up -d --no-build

# 5) 建管理员 + 载入样例数据
docker compose exec -T -e DJANGO_SUPERUSER_PASSWORD=bridge123 django `
  uv run --no-dev python manage.py createsuperuser --noinput --username admin --email admin@example.com
docker compose exec -T django uv run --no-dev python manage.py loaddata usual_setup
```

打开 <http://localhost:9000>，用 `admin / bridge123` 登录。

## 2. 常用运维命令

```powershell
cd deploy\server

docker compose ps                                  # 看容器状态
docker compose logs -f django                      # 跟日志
docker compose logs --tail=50 notifier             # 实时推送出问题先看它
docker compose restart django                      # 只重启 web
docker compose stop                                # 全部停掉（数据保留）
docker compose down                                # 删容器和网络（数据卷保留）
docker compose down -v                             # 连数据一起删，下次从空库开始
docker compose exec django bash                    # 进容器
docker compose exec -T django uv run --no-dev python manage.py <命令>
```

改了 Python 代码后：`docker compose restart django`（没有挂载源码，改代码要重新 build）。

## 3. 实测踩到的坑

| 现象 | 原因 | 解法 |
|---|---|---|
| `uv sync` 报 `Failed to connect to gitlab.com port 443` | 容器 DNS 把 gitlab.com 解析成 `::1` | 构建时传 `HTTPS_PROXY=http://http.docker.internal:3128`，并在 Dockerfile 里 `ARG` 声明 |
| `failed to fetch anonymous token ... dial tcp [2a03:...]` | Docker Hub 走 IPv6 超时（偶发） | 先 `docker pull python:3.15.0-trixie` / `-slim-trixie` / `ghcr.io/astral-sh/uv` 预热再 build |
| `./start-daphne.sh: cannot execute: required file not found` | Windows 检出成 CRLF，shebang 变成 `/bin/bash\r` | 把该文件转成 LF（`-replace "\r\n","\n"`）后重建镜像 |
| `ports are not available: 127.0.0.1:5432 ... access permissions` | 本机已装 PostgreSQL 占用 5432 | 覆盖文件里 `ports: !reset []`，不发布该端口 |
| compose 构建失败 | 它用 `server/Dockerfile`（没有 ARG） | 用 `Dockerfile.local`，或直接 `docker build` 后 `--no-build` |
| `just`/`uv` 在 Windows 上没有 | 项目脚本是 bash + GNU 工具 | 绕过 `just`，全部用 `docker compose exec` |

## 4. 中文汉化（方案 A，直接改模板/代码）

已改 39 个文件（`git status` 可见），覆盖主路径：

| 层 | 做法 |
|---|---|
| 模板文案 | 37 个模板里的英文直接换成中文；`<html lang="zh-CN">` |
| 桥牌术语 | `app/zh.py` 一处集中：`Pass/Double/Redouble → 不叫/加倍/再加倍`、`Incomplete/Passed Out → 叫牌中/四家不叫`、座位 `N/E/S/W → 北/东/南/西`、局况（双有局/南北有局…）、`Down 2 → 宕 2 墩` |
| 比赛状态 | `Tournament.status_display`（显示用）与 `status_str()`（逻辑用，仍返回英文名，避免模板里的比较失效） |
| 表格表头 | django-tables2 的 `verbose_name` 改成中文（牌副/牌手/结果/状态/比赛分…） |
| 表单 | `SignupForm` 的 label 与校验消息中文化 |
| 日期/数字 | `LANGUAGE_CODE = "zh-hans"`、`TIME_ZONE = "Asia/Shanghai"`；时长改成「3 天 5 小时前」 |
| 计分显示 | 墩数改成「南北 3 · 东西 2」，牌副标题改成「第1场 第1副，双无局，北家发牌」 |

**仍是英文的**（下一轮再做）：聊天框 placeholder、筛选下拉的 `--all--`、RSS/邮件正文、管理后台。

### 新手引导（后加的）

原版没有任何教学，所以补了三样：

| 东西 | 位置 | 说明 |
|---|---|---|
| 《怎么玩》 | `/guide/`、导航「怎么玩」、首页入口 | 中文规则速览（桌上四人 / 发牌 / 叫牌 / 打牌 / 算分）+ 本站操作 6 步 + 术语 10 条 |
| 状态提示条 | 牌桌页顶部 | `readers.get_interaction_hint()`：轮到你叫牌（绿）/ 等你出牌（绿）/ 等待某人（灰）/ 你是明手（蓝）/ 旁观中（蓝） |
| 提示按钮 | 导航栏「给我提示」 | 调 `readers.get_hint_for_player()`，用 AI 或启发式给一个建议叫品/出牌，文案已中文化 |

**还缺**：没有「人机练习桌」——**已经补上了，见下一节**。

### 练习桌（一个人 + 三个电脑）

| 文件 | 作用 |
|---|---|
| `app/practice.py` | `create_practice_hand()` 发牌坐人；`advance_bots()` 让电脑接着动 |
| `app/views/__init__.py: practice_view` | `POST /practice/`，建桌后跳转 |
| `models/common.py: PRACTICE_BOARD_GROUP = "P"` | 用牌副的 group 字母标记练习局，避免改表结构（没有迁移） |
| `models/hand.py` / `models/board.py` / `visibility.py` | 认这个标记：练习局没有赛制、只打一次、不打完不给别人看 |

规则：练习局的**电脑一律不叫牌**，所以叫牌一结束，练习者一定是庄家，能亲手把
自己的牌和明手的牌都打完。发牌人固定为南（练习者），由练习者先叫。

电脑的出牌走 `app.ai_bot.decide_play()`（没配 Claude 时就是「出最小的合法牌」）。
因为出牌改成了**同步**执行（人类点了之后，同一次请求里把电脑的应手走完），
`docker-compose.override.yaml` 里把 `ai-bot` 那个轮询容器停掉了，否则两边会抢。

```powershell
# 想恢复原来的轮询 bot（不推荐，会跟同步逻辑抢）
docker compose --profile ai-bot up -d ai-bot
```

改完要重新 build 才生效（源码没有挂载进容器）：

```powershell
cd deploy
docker build -f server/Dockerfile.local `
  --build-arg HTTPS_PROXY=http://http.docker.internal:3128 -t bridge-django .
cd server && docker compose up -d --no-build --force-recreate
```

## 5. 这个部署是什么模式

用的是 `project.dev_settings`：`DEBUG=True`、`SECURE_SSL_REDIRECT` 关闭、允许 localhost。
**只适合本机/内网试玩。** 要对外提供服务必须：

1. 换成 `project.prod_settings`（需要 HTTPS，否则所有请求 301 到 https）；
2. 加 Caddy 反代（项目自带 `docker-compose-caddy.yaml`，`COMPOSE_PROFILES=prod` 启用）拿证书 + 限流；
3. 把 `bridge-django` 推到镜像仓库，或者直接在目标机上 build（目标机也要能访问 gitlab/github）；
4. 注意 **AGPL-3.0**：内部使用没问题，对外提供网络服务则必须开源修改。
