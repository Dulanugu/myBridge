# 裁判台（P2 第一版）

裁判台是给赛事负责人用的，不是给选手用的。它能做四件事：看四家牌、暂停/恢复比赛、人工改分、导入导出 PBN；每一件会改变比赛结果的事都记一条日志。

## 谁能当裁判

`Player.is_director = True` 的人。没有单独的角色表：内部使用，管理员在 Django Admin 的「牌手」列表里勾上就行。

```text
/ admin / app / player / <某个牌手>  →  is_director ✔ 保存
```

普通牌手打开裁判台会得到 403；未登录会被送到登录页。

## 入口

| 地址 | 用途 |
|---|---|
| `/tournament/<pk>/director/` | 裁判台首页：牌局列表、暂停/恢复、改分、PBN |
| `/tournament/<pk>/director/pause/` | POST，暂停 |
| `/tournament/<pk>/director/resume/` | POST，恢复 |
| `/hand/<pk>/director/adjust/` | POST，人工改分或撤销 |
| `/tournament/<pk>/director/import-pbn/` | POST，导入 PBN 发牌 |
| `/hand/<pk>/pbn/` | 下载一副牌的 PBN |
| `/tournament/<pk>/pbn/` | 下载整场 PBN（比赛进行中仅裁判） |

比赛页右上角对裁判显示「裁判台」按钮。

## 看四家牌

`app/visibility.py` 里，`is_director` 的牌手看到 `CardVisibility.everything`，并且可以打开任意一手牌局页面（只读四家视图）。看得见不等于打得动：叫牌和出牌仍然只认座位，`may_control_seat` 没有因为裁判身份放宽。

打开牌局会写一条 `查看牌局` 日志，同一副牌 5 分钟内只记一次，免得每次刷新都刷屏。

## 暂停与恢复

`Tournament.paused_at` 不为空就是暂停中。

- 暂停后 `Hand.add_call` / `add_play_from_model_player` 直接拒绝（「比赛已暂停，等裁判恢复后再叫牌/出牌。」）；
- `ai_bot` 跳过暂停中的比赛，不会替掉线的人出牌；
- `tournament_clock` 跳过暂停中的比赛，截止时间不会在暂停期间跑掉；
- 恢复时把 `play_completion_deadline` 顺延暂停的时长，所以暂停是「白送」的时间。

## 人工改分

`ScoreAdjustment` 一副牌最多一条，记南北/东西各得多少百分比（合计必须 100）和原因。

- 改过的牌，桌面上打出的结果作废，按判给的比例计入名次；`matchpoints_by_pair` 会把它当作一条 `AdjustedHand`，和规则第 12 条的自动判分走同一条路。
- 可以撤销；撤销后恢复桌面结果。
- 改分和撤销都写日志，记下是谁、改了哪副、改成了多少、为什么。

## PBN

- 导出：一副牌用 `app/pbn.py` 的 `pbn_for_hand`，整场用 `pbn_for_tournament`；发牌、庄家、局况、四家姓名、定约/结果都会写进标准标签。
- 导入：只认 `Board` `Dealer` `Vulnerable` `Deal` 四个标签，其余标签忽略。每手必须 13 张、四家合起来 52 张不重不漏，否则整份文件拒绝并提示原因。牌副编号接在已有序号后面，分组字母由裁判填（默认 `P`）。
- 导入会写一条 `导入 PBN` 日志。

## 日志

`DirectorAction` 只读地出现在 Admin 里（可以看，不能改），裁判台页面底部也列出最近 100 条。类型：暂停、恢复、人工改分、撤销改分、查看牌局、导入 PBN。

## 还没做的

- 每场比赛单独指定裁判（现在 `is_director` 是全局的）；
- 操作日志的导出与检索；
- 观战延迟（P2 的另一条线）。
