---
name: tensorart-account-ops
description: Tensor.art 邮箱登录、token 复用与续期、代理轮换、Access key 创建和每日算力读取
---

# Tensor.art 账号运营与凭据

1. **登录现实**：Tensor.art 只有邮箱 magic link 和第三方 OAuth，没有密码登录。新号仍需一封邮箱链接；同一账号后续用 `ta_token_prod`（30 天 JWT，存在 `accounts.txt` 第 4 列）即可，不必重复收信。成功条件是拿到 `ta_token_prod` 并解析出 `userId`，不要只看 `page.url`，登录后可能停在 `/` 或 `/settings/profile`。
2. **令牌续期**：用 `Authorization: Bearer <ta_token_prod>` + `x-device-id=<JWT.deviceId>` 调 `GET https://api.tensor.art/user-web/v1/auth/sync`，成功后返回 `data.accessToken`（同 userId，再续 30 天）。写回前校验 userId 一致，更新 `accounts.txt` 第 4 列和 `accounts_meta.by_key`；旧 token 通常还可用。`auth/sync` 不需要签名，其他 `/user-web` 接口通常要 `x-request-sign`。
3. **浏览器登录态**：只给新 context 加 `ta_token_prod` cookie 不能恢复网页登录（会跳 `/login`）。保存完整 Playwright `storage_state`（cookies + localStorage）后可复用；把其中 `ta_token_prod.value` 换成另一账号当前 token（domain `.tensor.art`）也能登录，用此方法可以免掉逐个收信。storage_state 含凭据，文件权限 600，禁止回显。
4. **邮件等待坑**：手工构造 `TensorArtAdapter` 时必须设置 `ad.mail_client`，或走 `prepare_identity()`，否则 `_wait_for_magic_link` 一直空转。只接受 `receivedAt` 晚于本次发信时间的邮件，旧链接可能过期或已消费；IMAP SSL 抖动要捕获重试，不要立刻退出浏览器，否则发信可能未完成。
5. **Cloudflare 与代理**：用真机 Chrome（`channel="chrome"`）+ 当前代理；`_wait_home_ready()` 等登录按钮出来，Cloudflare 卡住属于暂态失败。批量 10 个时 1 次 Cloudflare 首页超时，交调度器换节点重试即成功。代理池要有多个独立出口才会轮换：Clash 的 `clash-verge.yaml` 中有 per-node `listeners`（`type: http`、`listen: 127.0.0.1`、17891–17932、`proxy: <节点名>`），用 `BuiltinProxyStore.import_static_proxies()` 导入为 `http://127.0.0.1:<port>`，再 `probe_entry()` 验活；禁用重复的共享入口 `127.0.0.1:7897`。验活失败的条目保持 unavailable，让 `ProxyRotator` 跳过。
6. **Access key 不是 TAMS**：界面是 `https://tensor.art/settings/access-key`。TAMS 是另一套开发者服务，不认 Tensor 的 `ta_token_prod`；用户说“AK”时先回来看这个页面。
7. **AK 接口**：`GET /user-web/v1/access_key/list`，`POST /user-web/v1/access_key/create`（空 body）。`create` 返回 `data.accessKey`（`ak_tensor_…`，53 字符）和 `createdAt`；每账号上限 5 个，已有就不要重复建，list 为空才 create。AK 不能替代 `accounts.txt` 第 4 列的会话 token，单独存到 `results/tensor_art_access_keys.json` / `.txt`（mode 600，含 email、uid、access_key、daily_credits、created_at）。
8. **AK 接口签名**：直连必须带 `Authorization: Bearer <ta_token_prod>`、`x-device-id`，以及 `x-request-sign`、`x-request-timestamp`、`x-request-sign-type: HMAC_SHA256`、`x-request-sign-version: v1`、`x-request-package-id: 3000`、`x-request-package-sign-version: 0.0.1`、`x-request-lang: en-US`。缺失签名会得到 HTTP 405 + `{"code":20000,"errCode":"SYSTEM.FAIL"}`，不要误判成登录失效。可在登录后的页面监听请求捕获签名头；同一 path 的签名在时间窗内可跨账号使用（实测 33 秒内给 10 个账号 create 全成功），但 timestamp 会过期，当场用。`requests` 直连 `api.tensor.art` 可能 SSL EOF，带本地代理或改用浏览器上下文。
9. **每日算力**：右上角头像 **hover**（不是 click，click 会进 `/u/<id>`）打开“我的算力”，显示“每日 / 永久”。前端 `useCreditsQuery()` 对应 `GET /user-web/v1/user/credits`，字段 `dailyAmount`（Tensor 站）、`hubDailyAmount`、`promotionAmount`、`activity.availableAmount`、`hasAccountTypes`。因为 SSR/缓存，不一定在 Network 里看到这个 XHR；直接读菜单文本也可靠。实测 11 个新号每日 50.00，旧号 18.07。
10. **台账与验收**：`accounts.txt` 第 4 列是会话 token，不是 Access key。写台账只用 `StandardRunner.save_success` 或既有跨进程锁；任何外部批量改写前先备份并核对行数，本轮曾出现丢行。相关文件：`sites/tensor_art.py`、`tests/test_tensor_art.py`、`results/tensor_art_access_keys.*`。跑批量用 `python main.py --run tensor_art --count N`，默认单线程。基线：10/10 注册成功（11 次尝试，1 次 Cloudflare 自动换节点），12 个账号 AK 全部 53 字符，11×50.00 + 18.07 = 568.07 每日算力。
