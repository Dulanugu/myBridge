# 上游来源与同步

本仓库由两个上游项目派生，**不是**从零开始。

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

## frontend/

| 项 | 值 |
|---|---|
| 上游 | https://github.com/skyying/bridge-game |
| 分支 | `master`（本地 clone 停在 `feat/local-firebase-emulator`） |
| 分叉点 | `ac375a1`（fix: make the game usable locally with Firebase emulators） |
| 许可证 | MIT |
| 现状 | **尚未接入后端**，仍是 Firebase 版；后续按 `docs/` 的方案改造 |

## 注意

- 两个上游的默认分支不同：后端是 `main`，前端是 `master`。
- 前端目前无法重新构建（`node-sass@4` 需要 Node ≤ 14），需要先迁到 Vite；详见 `docs/`。
- `backend` 里的 `docker-compose.yaml`、`Dockerfile` 来自上游；本地部署的改动见 `deploy/README-local.md`。
