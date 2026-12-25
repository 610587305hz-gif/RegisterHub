# Fork 来源与后续改动

本文件说明这份 RegisterHub 工作副本的基线来源、后续提交改了什么，以及哪些本地文件不会入库。

## 上游与基线

| 项目 | 值 |
| --- | --- |
| 本 fork | [610587305hz-gif/RegisterHub](https://github.com/610587305hz-gif/RegisterHub) |
| Fork 自（上游） | [waw666waw666/RegisterHub](https://github.com/waw666waw666/RegisterHub) |
| GitHub 关系 | `fork: true`，parent = `waw666waw666/RegisterHub`（GitHub Fork 功能创建） |
| 基线提交 | `393435d5358108ea9e00332608e2dd9a54200a19` (`Update Discord invite link`) |
| 基线日期 | 2026-12-23 00:11:27 +08:00 |
| 许可 | Apache License 2.0（保留原 [LICENSE](LICENSE)） |
| 本分支 | `main` |

本仓库是通过 GitHub Fork 功能创建的派生仓库，fork 自 `waw666waw666/RegisterHub`，并从 `393435d` 基线继续开发。

## 基线之后的改动

以下按主题分组，完整逐提交记录以 `git log 393435d..HEAD` 为准。

| 提交 | 内容 |
| --- | --- |
| `5073606` | 单线程批量调度、重试/熔断/续跑与代理轮换 |
| `c05ba9a` | 多站点 `by_site` 归属、Outlook Junk 与临时邮箱读取修复 |
| `ab0fc3c` | Sichang 注册适配器 |
| `399f137` | Tensor.art magic-link 注册适配器 |
| `07cfaf1` | EchoPai 注册 + 邮箱验证 + `eps_live_` API key 流程 |
| `5d8234d` | Fork 来源、站点说明与 Tensor.art 工程技能 |
| `a0c98ec` | `.gitignore` 排除本地工具与 macOS 文件 |

### 1. 单线程批量调度与代理轮换

- 新增 `core/batch_scheduler.py`：批次状态文件 `results/batch_state/<site>.json`、有限重试、连续失败熔断、冷却、恢复续跑、`ProxyRotator` 最少最近使用选择。
- `core/runner.py` 在 `batch.enabled=true` 时对同一站点执行串行批次；每个账号尝试前选代理，失败切换代理并记录，成功立即写成功数。
- 文档：`docs/BATCH_SCHEDULER.md`；测试：`tests/test_batch_scheduler.py`。

### 2. 多站点台账归属与邮箱兼容

- `core/exporter.py` / `web/studio_bridge.py` 支持 `accounts_meta.by_site`，同一邮箱在多个站点注册时按 **邮箱 + username** 归属，不再被 `by_email` 的单条记录误导。
- `core/mail_builtin.py`：Outlook IMAP 同时读取 INBOX 和 Junk，避免验证码被丢进垃圾箱；IMAP 打开支持指定 folder。
- `core/mail_client.py`：补 mydisposable / maildrop 临时邮箱后端，保存/恢复已申请邮箱会话；GuerillaMail 改为完整列表并保留 HTML 链接；补充错误摘要。

### 3. 新站点适配器

- `sites/sichang.py` + `tests/test_sichang.py`：思畅 AI 注册，邮件验证链接 + 登录复核；复杂 Turnstile/条款确认按配置人工或自动处理，支持 pending 断点恢复。
- `sites/tensor_art.py` + `tests/test_tensor_art.py`：Tensor.art 邮箱 magic-link 注册；成功后保存 `ta_token_prod`（30 天会话 JWT），并支持 `auth/sync` 续期/复用。
- `sites/echopai.py` + `tests/test_echopai.py`：EchoPai（回声投研）邮箱密码注册；自动发 6 位邮箱验证码，`email_verified=true` 后自动 `api-keys/ensure`，保存 `eps_live_` API key。

各站点入口、登录方式、凭据语义与注意事项见 [docs/SITE_ADAPTERS.md](docs/SITE_ADAPTERS.md)。

### 4. 工程技能与说明

- 新增 `skills/tensorart-account-ops.md`：Tensor.art 的 magic link、token 复用/续期、`storage_state` 换号、Access key HMAC 签名、每日算力字段和台账注意事项。
- 仓库内工程技能数量从 6 更新为 7（中英文 README 同步）。

## 验证

同步前全量测试：**336 passed in 57.34s**。

```bash
python -m pytest -q
python -m pytest tests/test_batch_scheduler.py tests/test_tensor_art.py tests/test_echopai.py tests/test_sichang.py -q
```

真实站点试跑使用本机 `results/builtin_mail.db` 和 `results/builtin_proxies.db`，这些运行数据没有进入 Git。

## 不会提交的本地内容

以下内容已在 `.gitignore` 或 `.git/info/exclude` 排除，**包含真实凭据/运行数据，绝不进版本库**：

- `results/`（账号台账、邮箱池、代理池、快照、API key 文件）
- `config.json`、`.env`、`*.db`、`*.lock`
- `.tools/`、`scratch/`、`outlook-auto-register/`
- `.venv/`、`.DS_Store`、`__pycache__/`、`.pytest_cache/`

克隆后请用 `config.example.json` 自行配置；不要在本仓库提交任何邮箱、密码、Token、API key 或代理凭据。
