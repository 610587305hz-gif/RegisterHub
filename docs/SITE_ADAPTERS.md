# 站点适配器说明

本文档记录本仓 `sites/` 下各适配器的入口、登录方式、验证步骤、凭据语义和注意事项。运行前先看各适配器的 `site_name`：它同时是 `results/batch_state/<site>.json` 与 `accounts_meta.by_site.<site>` 的 key，不能随意改名。

## 通用约定

- 适配器入口：`sites/<site>.py`，实现 `BaseSiteAdapter` 的 `target_url` / `prepare_identity` / `fill_form` / `submit_and_confirm` / `run`。
- 账号台账：`results/accounts.txt`，四段格式 `email----password----username----api_key`。**`api_key` 是站点当前可用的核心凭据**：不同站点含义不同，见下表。
- 站点归属：`results/accounts_meta.json` 的 `by_site[site][email]` 记录 `created_at`、`username`（以及本 fork 写入的 `email_verified` 等可选字段）。同一邮箱可以在不同站点复用，但同一邮箱在同一站点只能登记一次。
- 批量：`config.json` 中 `batch.enabled=true`、`mail.provider=builtin`、`browser.proxy_mode=builtin`；详见 `docs/BATCH_SCHEDULER.md`。`config.json` 已被 `.gitignore` 忽略，不要提交。
- 凭据文件 `results/` 下的账号、邮箱池、代理池、快照和 API key **绝不提交**；也不要在聊天/日志里输出完整的密码、JWT 或 API key。
- 代理池必须有多个独立出口；共享的 Clash 混合端口（例如 `127.0.0.1:7897`）不算多条独立代理。代理池里没有可用条目时批次会暂停，不会静默回退直连。

## 适配器一览

| 适配器 | 目标 | 登录/验证 | `accounts.txt` 第 4 列 | 测试 |
| --- | --- | --- | --- | --- |
| `demo_site` | 内嵌 data URI 注册表 | 本地演示表单，无真实站点 | 演示值 | 仓库既有测试 |
| `automation_exercise` | https://automationexercise.com/signup | 标准两步基准注册表单 | 该站返回的 Key | 仓库既有测试 |
| `sichang` | https://sichang.xyz/register | 邮箱 + 密码 + 邮箱验证链接 + Turnstile/条款确认 | 无独立 key，保存身份与登录复核结果 | `tests/test_sichang.py` |
| `tensor_art` | https://tensor.art/ | 仅邮箱 magic link（无密码登录） | `ta_token_prod` 30 天会话 JWT | `tests/test_tensor_art.py` |
| `echopai` | https://app.echopai.com/terminal | 邮箱 + 密码 → 6 位邮箱验证码 | `eps_live_…` API key（`email_verified=true` 后自动生成） | `tests/test_echopai.py` |

### `sichang` — 思畅 AI

- 注册页：`https://sichang.xyz/register`；填邮箱、密码、确认密码，提交后等验证邮件。
- 页面有年龄/条款确认复选框与 Turnstile；`defaults.auto_confirm=true` 时可自动勾选，但仍需站点原生验证通过/可见窗口配合。
- 流程支持 pending 断点：创建但未验证的账号会加密保存（`results/sichang.pending`），重跑可续。
- 成功标准是进入 `/chat` 并完成登录会话复核；不是只看“邮件已发送”。
- 只支持内置邮箱池（`mail.provider=builtin`）和指定的邮件链；不要拿未确认的收件地址当成功。

### `tensor_art` — Tensor.art

- 入口：`https://tensor.art/`。选择 Sign In/登录 → 填邮箱 → Continue → 等待 Cloudflare → 从邮箱取 `Sign in to Tensor.Art` 登录链接。**没有密码登录**。
- 成功后取 `ta_token_prod` cookie 并解析 JWT 的 `userId`；这串 cookie 就是 `accounts.txt` 第 4 列的 `api_key`（30 天会话）。也支持 `GET https://api.tensor.art/user-web/v1/auth/sync`（Bearer + `x-device-id`）换新 token。
- Access key 是另一套东西：`/settings/access-key` 的 Tensor skills key（`ak_tensor_…`），通过带 HMAC 签名的 `/user-web/v1/access_key/list|create` 管理，不能替代第 4 列的会话 token。详见 `skills/tensorart-account-ops.md`。
- 每日算力在头像 **hover** 菜单的“我的算力”（每日/永久）；`user/credits` 接口对应 `dailyAmount` 等字段，SSR/缓存时未必能看到 XHR。
- 依赖内置邮箱池；Cloudflare 首页失败是暂态，交给批调度换代理重试，不要直接判账号失败。

### `echopai` — EchoPai（回声投研）

- 入口：`https://app.echopai.com/terminal`（`/zh/` 是营销站；`/go/app` 会跳转到这里）。
- 注册弹窗字段：邮箱、昵称（选填）、密码（至少 8 位）、确认密码。`POST https://api.huishengpai.com/api/v1/user/register` → 201 + JWT；默认 `tier=trial`，7 天试用，无需绑卡/邮箱验证码即可先试用。
- 完整链路：`POST /user/me/send-verification` → 邮箱主题「【EchoPai】邮箱验证码」取 6 位码（10 分钟有效）→ `POST /user/me/verify-email {"code":"…"}` → 确认 `/user/me` 的 `email_verified=true` → `POST /me/api-keys/ensure` 取 `secret`（`eps_live_…`）。
- 成功写台账时 `api_key` 是 `eps_live_` API key（邮箱验证后自动生成），`email_verified=true`；`accounts_meta.by_site.echopai` 也会记该状态。不要再把第 4 列写成注册返回的 JWT。
- API key 可用于 `https://mcp.huishengpai.com/mcp`（该 MCP 的 `Authorization: Bearer <eps_live_>`）；`whoami` 可查档位/额度（trial 500 credits/月）。创建 key 的接口还有 `POST /api/v1/me/api-keys`，但邮箱验证后 `ensure` 已经自动创建，不要重复创建。
- 该站注册无需邮箱验证码才能完成注册，但**必须验证邮箱**才会出专属 API key；只注册不验证时 `/me/api-keys` 的 `keys` 数组为空。

## 运行

```bash
python main.py --list                         # 看已装载适配器
python main.py --run echopai --count 1        # 单号闭环
python main.py --run tensor_art --count N     # 批量
```

单线程是默认纪律；等 `--count` 跑完再运行下一批。批量状态可恢复：`results/batch_state/<site>.json` 完成前重跑会从 `success_count` 继续。
