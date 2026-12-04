# 安卓 APK

> 2026-12-04。`android/` 是一个最小 WebView 壳：一个 Activity + 一个 WebView，加载
> `https://frp-end.com:34891`。没有 Capacitor、没有 npm 依赖、没有前端构建 ——
> 网页还在服务器上，改完即生效，不用重新发版。

## 怎么出包

GitHub → **Actions** → 左侧选 **「安卓 APK」**（它是独立的一个 workflow，不在 CI 里）
→ **Run workflow**。约 1 分钟，产物在运行页底部的 **Artifacts → bridge-apk-<编号>**。

**普通 push 和 PR 都不会出包**（CI 只跑后端测试和 lint）。只有两种情况会构建：
手动点上面的按钮，或者推一个 `v*` tag。

job 里做的事：JDK 17 + Gradle 8.9 → 从 Secrets 解出签名密钥 →
`gradle assembleRelease` → `apksigner verify`（没签名就红）→ 上传 artifact（保留 90 天）。
**本机不需要装 Android SDK 或 Android Studio。**

## 怎么装

1. 下载 artifact 的 zip，解压得到 `app-release.apk`。
2. 传到手机（微信 / 网盘 / 数据线都行）。
3. 点开安装，允许"安装未知应用"。国产 ROM 会提示"未经安全检测"，选"仍然安装"。
4. 打开后直接进站点 —— 前提是 docker 服务和 frp 隧道开着。

## 为什么自签证书也能打开

`app/src/main/res/xml/network_security_config.xml` 把隧道代理那张自签证书
（`CN=frp-end.com`，取自 `server_tls_certs` 卷，2036 年到期）钉进了 App 的信任锚。
信任范围只限这个 App，手机的系统证书库不动 —— 这也是为什么 App 能打开、
而浏览器会弹"不安全"。

同时保留了 `src="system"`：将来换成 Let's Encrypt / Cloudflare Tunnel 的真证书，
只要域名不变，**不用重新打包**也能继续用。

## 签名密钥（丢了很麻烦）

| | |
|---|---|
| keystore | `%USERPROFILE%\.bridge-android\bridge-release.keystore`（**不入库**） |
| alias | `bridge` |
| 密码 | 同目录 `README-重要.txt` |
| GitHub Secrets | `BRIDGE_KEYSTORE_BASE64` / `BRIDGE_KEYSTORE_PASSWORD` / `BRIDGE_KEY_ALIAS` / `BRIDGE_KEY_PASSWORD` |

**同一个 App 的后续版本必须用这把密钥签**，否则手机拒绝覆盖安装，只能卸载重装。
`versionCode` 取 CI 的 `run_number`，所以每个新包都比旧包大，手机认它是升级。

## 已知限制

- **iOS 没有对应物**：ipa 要 Mac + 苹果账号（¥688/年），或者走 Safari"添加到主屏幕"。
- **换端口/域名就要重打包**：地址写死在 `app/src/main/res/values/strings.xml` 的
  `start_url`；换了 frp 端口，或隧道证书的 CN 变了，要改地址 / 换
  `app/src/main/res/raw/bridge_ca.crt` 再出一次包。
- **纯 WebView**：没有推送通知、没有相机扫码、没有离线可用（要接 Capacitor 插件）。
- **改坏了 Android 代码，CI 不会告诉你**：apk job 只在手动触发时跑，得自己点一次。
