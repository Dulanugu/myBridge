# 手机端与 PWA

> 2026-12-04。记录"能不能装到手机上"这件事现在做到了哪一步、还差什么。

## 现在是什么状态

| 能力 | 状态 | 说明 |
|---|---|---|
| Web App Manifest | ✅ | `/manifest.webmanifest`，应用名、图标、`display: standalone` |
| 图标 | ✅ | 192 / 512 / maskable 512 / Apple touch 180，绿色底 + 白色黑桃 |
| Service Worker | ✅ | `/sw.js`，只缓存 `/static/`，页面和接口一律走网络 |
| 页面接入 | ✅ | `base.html` 的 head + 注册脚本 |
| 可信 https | ❌ | 现在隧道里跑的是**自签证书**，手机不认 |
| 离线可用 | ❌ | 刻意不做：牌桌数据"过期"比"打不开"更危险 |
| iOS 启动图 / 安全区 | ❌ | 需要 `viewport-fit=cover` + `env(safe-area-inset-*)`，会牵动牌桌布局 |

## 四个文件，各自干什么

| 文件 | 作用 |
|---|---|
| [app/views/pwa.py](../backend/project/app/views/pwa.py) | 在**根路径**发出 manifest 和 sw.js；sw.js 带 `Service-Worker-Allowed: /` |
| [app/static/app/sw.js](../backend/project/app/static/app/sw.js) | Service Worker：静态资源 `stale-while-revalidate`，其它一律不管 |
| [app/static/app/icons/](../backend/project/app/static/app/icons) | 4 张图标 |
| [app/templates/base.html](../backend/project/app/templates/base.html) | head 里的 manifest / 图标 / theme-color，页面末尾注册 worker |

**为什么 manifest 和 sw.js 不走 `/static/`**：Service Worker 只能控制自己 URL 之下的页面，
放在 `/static/app/sw.js` 就什么都控制不了；manifest 的 `scope` 又是相对它自身 URL 解析的，
放在 `/static/` 下就抢不到 `/`。两个都必须在根路径。

**为什么只缓存 `/static/`**：这里的每个状态都是"一秒前发生了什么"（轮到谁、叫到哪、
裁判有没有暂停）。从缓存里拿等于给玩家看一张无法察觉的过期牌桌。宁可多一次请求。

## 怎么验证

桌面 Chrome（`http://localhost:9000` 也算安全上下文）：

1. F12 → **Application → Manifest**：能看到名字、图标、`standalone`，没有红色报错。
2. F12 → **Application → Service Workers**：状态 `activated`，勾上 Offline 后静态资源仍能加载。
3. 地址栏右侧应出现"安装"图标（装好后会独立窗口打开，没有地址栏）。

手机：**必须 https 且证书受信任**，否则浏览器连注册 worker 的资格都不给。

## 下一步（按顺序）

1. **拿到可信 https**（Cloudflare Tunnel 免费 / Tailscale / 便宜域名 + Let's Encrypt）。
   有了它，Android 和 iOS 都能"添加到主屏幕"。
2. 真机验收牌桌：360px 宽度下四家座位、出牌点击热区、横屏、iOS 底部工具栏。
3. 想做装机 APK 再套 Capacitor（见 `docs/待办与路线.md`）。

## 已知的坑

- **`viewport-fit=cover` 暂时没加**：加了就要处理刘海和 iOS 安全区，否则牌桌顶部会被
  状态栏压住。等真机验收那一轮一起做。
- **改 `bridge.css` 后第一次打开可能还是旧样式**：`stale-while-revalidate` 会先给旧的、
  后台更新。要立刻生效就把 `sw.js` 里的 `CACHE_NAME` 版本号加一。
- **`/sw.js` 和 `/manifest.webmanifest` 要进 Caddy 白名单**：白名单是从 Django 的 URL
  配置自动生成的（`app/caddy_allowlist.py`），路由加了就自动有了，除非它跑在
  `DELIBERATELY_UNALLOWED` 里。
