# myBridge

内部桥牌服务：复式比赛 + 教学 + 练习桌，中文界面。

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![CI](https://github.com/Dulanugu/myBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Dulanugu/myBridge/actions/workflows/ci.yml)

- 后端与界面：Django 6 服务端渲染（模板 + htmx + SSE）
- 数据库 / 缓存：PostgreSQL 17 / Redis 8
- 部署：Docker Compose

## 目录

```
backend/     Django 服务（fork 自 offby1/bridge-server，AGPL-3.0）
deploy/      部署说明与本地改动
docs/        评估、规划、分工、参考资料
LICENSES/    第三方许可证全文
NOTICE       来源与版权声明
UPSTREAM.md  上游分叉点与同步方法
```

> 参考用的 React 牌桌（WoW Bridge，MIT）**不在本仓库**，见 [`docs/related-projects.md`](docs/related-projects.md)；
> 需要时从 <https://github.com/skyying/bridge-game> clone。

## 快速开始

```bash
cp .env.example backend/.env       # 填一个 DJANGO_SECRET_KEY
cd backend
docker compose up -d --build       # 首次构建较慢（要编译 DDS）
```

打开 <http://localhost:9000>。详细步骤（含 Windows 上的坑）见
[`deploy/README-local.md`](deploy/README-local.md)。

## 现在的状态

| 功能 | 状态 |
|---|---|
| 中文界面 | ✅ 已完成 |
| 练习桌（你 + 3 个电脑） | ✅ 已完成 |
| 新手引导页 / 状态提示 | ✅ 已完成 |
| 比赛轮转与计分 | ✅ 上游已有 |
| 裁判模式（看四家牌） | ❌ 待做（P2） |
| 教学模块 | ❌ 待做（P3） |
| 移动端适配 | ❌ 待做（P1） |
| 断线重连 / 托管 | ❌ 待做（P1） |

## 路线图与分工

- [`docs/规划.md`](docs/规划.md) —— **当前计划**：2 人分工、6 周排期、技术决策
- [`docs/分工与路线图.md`](docs/分工与路线图.md) —— 长期：六条工作流、按人数分工、13 周排期
- [`docs/桥牌项目对比与整合评估.md`](docs/桥牌项目对比与整合评估.md) —— 与另一个开源项目的对比、整合路线
- [`docs/仓库整合与合规方案.md`](docs/仓库整合与合规方案.md) —— 许可证、分发边界、行动清单
- [`docs/related-projects.md`](docs/related-projects.md) —— 可复用的开源项目清单

## 参与开发

`main` 分支受保护：不能强推、不能删除，改动要走 PR。CI 会自动检查密钥泄漏、大文件和 Python 语法。

```bash
git clone git@github.com:Dulanugu/myBridge.git
git checkout -b feat/你的功能
# 改代码……
git commit -m "说明你改了什么"
git push -u origin feat/你的功能
```

然后在 GitHub 上开 Pull Request。

## 许可证

整体以 **AGPL-3.0** 发布（因为后端派生自 AGPL 项目）。第三方组件许可见 `NOTICE` 与 `LICENSES/`。

> ⚠️ 已知缺口：规则库 `bridge`（gitlab.com/offby1/bridge）**未声明许可证**。
> 内部使用风险低；对外交付前必须解决（联系作者或重写规则层）。
