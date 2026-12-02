# 上游来源与同步

本仓库派生自一个上游项目，**不是**从零开始。

## backend/

| 项 | 值 |
|---|---|
| 上游 | https://gitlab.com/offby1/bridge-server |
| 分支 | `main` |
| 分叉点 | `e7c4de9`（Merge branch 'easy-upgrades'） |
| 许可证 | AGPL-3.0 |
| 本地改动 | 中文界面、练习桌、新手引导、若干 bug 修复 |

同步上游：

```bash
git remote add upstream-backend https://gitlab.com/offby1/bridge-server.git
git fetch upstream-backend
git log --oneline HEAD..upstream-backend/main     # 看看上游多了什么
git cherry-pick <commit>                          # 挑需要的
```

## 已移出的参考项目

`skyying/bridge-game`（"WoW Bridge"，MIT）曾是本仓库的 `frontend/`，**已移出**，原因是：

- 它依赖 Firebase，无法直接接入本后端；
- 构建链过旧（`node-sass@4` 需要 Node ≤ 14）；
- P1 阶段不上 SPA，留在仓库里只会让人误以为它是项目的一部分。

需要参考时从上游获取：<https://github.com/skyying/bridge-game>（分支 `master`）。
本地副本在 `D:\myBridge-reference\wow-bridge`。

## 注意

- `backend` 里的 `docker-compose.yaml`、`Dockerfile` 来自上游，但**构建上下文已调整**（从 `../server/` 改为 `backend/` 自身），同步上游时要留意冲突。
- 本地部署的改动见 [`deployment.md`](deployment.md)。
