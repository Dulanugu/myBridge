# myBridge

内部桥牌服务：复式比赛 + 教学 + 练习桌，中文界面。

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![CI](https://github.com/Dulanugu/myBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Dulanugu/myBridge/actions/workflows/ci.yml)

- 后端与界面：Django 6 服务端渲染（模板 + htmx + SSE）
- 数据库 / 缓存：PostgreSQL 17 / Redis 8
- 部署：Docker Compose

## 目录

```
backend/      Django 服务（fork 自 offby1/bridge-server，AGPL-3.0）
  ├── project/    应用代码（模型 / 视图 / 模板 / 静态资源）
  ├── Dockerfile
  ├── docker-compose.yaml
  └── .env.example
docs/         部署、规划、分工、参考
.github/      CI（密钥检查、大文件、Python 语法）
LICENSE       AGPL-3.0 全文
NOTICE        来源与版权声明
```

> 参考用的 React 牌桌（WoW Bridge，MIT）**不在本仓库**，见 [`docs/related-projects.md`](docs/related-projects.md)；
> 需要时从 <https://github.com/skyying/bridge-game> clone。

## 快速开始

```powershell
git clone git@github.com:Dulanugu/myBridge.git
cd myBridge

copy backend\.env.example backend\.env    # 把 DJANGO_SECRET_KEY 改成随机 50 位
cd backend
docker compose up -d --build              # 首次 5–10 分钟（要编译 DDS）
```

打开 <http://localhost:9000>。更多（含 Windows 上的坑）见 [`docs/deployment.md`](docs/deployment.md)。

## 现在的状态

| 功能 | 状态 |
|---|---|
| 中文界面 | ✅ 已完成 |
| 练习桌（你 + 3 个电脑） | ✅ 已完成 |
| 新手引导页 / 状态提示 | ✅ 已完成 |
| 比赛轮转与计分 | ✅ 上游已有 |
| 断线重连 | ✅ 已完成（ReconnectingEventSource + 服务端快照） |
| 超时托管 | ✅ 已完成（默认 120 秒，可按比赛配置，0=关闭） |
| 大厅 / 私人房间 | ✅ 已完成（房间号邀请、两对到齐手动开赛） |
| 规则回归测试 | ✅ 50 副固定种子牌例 |
| 练习桌难度 | ✅ 简单 / 普通 |
| 裁判台（看四家牌 / 暂停 / 改分 / 日志） | ✅ 已完成（P2 第一版） |
| PBN 导入导出 | ✅ 已完成 |
| 教学模块 | ✅ 第一版（4 课 + 小测验 + 完成记录） |
| 移动端适配 | ❌ 待做（P1） |

## 路线图与分工

- [`docs/规划.md`](docs/规划.md) —— **当前计划**：2 人分工、6 周排期、技术决策
- [`docs/联机功能与对比.md`](docs/联机功能与对比.md) —— 大厅/房间怎么用、与 BBO/RealBridge 的功能对比、下一步优先级
- [`docs/教学模块.md`](docs/教学模块.md) —— 课程内容放在哪、怎么加一课/一道题
- [`docs/deployment.md`](docs/deployment.md) —— 部署、运维命令、踩过的坑
- [`docs/upstream.md`](docs/upstream.md) —— 从哪 fork 的、怎么同步上游
- [`docs/分工与路线图.md`](docs/分工与路线图.md) —— 长期：六条工作流、按人数分工、13 周排期
- [`docs/桥牌项目对比与整合评估.md`](docs/桥牌项目对比与整合评估.md) —— 与另一个开源项目的对比、整合路线
- [`docs/仓库整合与合规方案.md`](docs/仓库整合与合规方案.md) —— 许可证、分发边界、行动清单
- [`docs/related-projects.md`](docs/related-projects.md) —— 可复用的开源项目清单
- [`backend/docs/README.referee.md`](backend/docs/README.referee.md) —— 裁判台：权限、暂停、改分、PBN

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

整体以 **AGPL-3.0** 发布（因为后端派生自 AGPL 项目）。第三方组件许可见 `NOTICE`。

> ⚠️ 已知缺口：规则库 `bridge`（gitlab.com/offby1/bridge）**未声明许可证**。
> 内部使用风险低；对外交付前必须解决（联系作者或重写规则层）。
