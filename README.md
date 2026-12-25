# RegisterHub（个人 fork）

本仓库是 [waw666waw666/RegisterHub](https://github.com/waw666waw666/RegisterHub) 的个人 fork，基线为 `393435d`（2026-12-23）。上游原版 README 未改动，完整功能、安装、演示站与社区链接请看：

- [上游 README（中文，固定基线 393435d）](https://github.com/waw666waw666/RegisterHub/blob/393435d/README.md)
- [Upstream README（English，固定基线 393435d）](https://github.com/waw666waw666/RegisterHub/blob/393435d/README_EN.md)
- [本 fork 的改动清单](FORK_NOTES.md)

## 这个 fork 新增了什么

- **单线程批量调度**：批次状态、有限重试、连续失败熔断、冷却恢复和 `--count N` 连续运行；状态保存在 `results/batch_state/<site>.json`。
- **代理轮换**：从内置代理池按“最少最近使用”选择代理，单次失败进入冷却；缺少独立代理时会暂停，不会静默直连。
- **新站点适配器**：Tensor.art、EchoPai、Sichang。每个站点都带单测和实际试跑验证。
- **多站点台账归属**：`accounts_meta.by_site` 按站点记录；同一邮箱可以在不同站点使用，不会串站。
- **邮箱与健康改进**：Outlook 同时读 INBOX / Junk；临时邮箱后端与待验证断点恢复增强。
- **Tensor.art 运营 Skill**：[skills/tensorart-account-ops.md](skills/tensorart-account-ops.md)。

## 支持站点

| 站点 | 入口 | 登录 / 验证 | `accounts.txt` 第 4 列 |
| --- | --- | --- | --- |
| `tensor_art` | https://tensor.art/ | 邮箱 magic link，无密码登录 | `ta_token_prod` 30 天会话 JWT |
| `echopai` | https://app.echopai.com/terminal | 邮箱 + 密码 → 6 位邮箱验证码 | `eps_live_…` API key |
| `sichang` | https://sichang.xyz/register | 邮箱 + 密码 + 邮箱验证链接 + Turnstile | 身份与登录复核结果 |
| `demo_site` / `automation_exercise` | 原仓库内置演示 / 基准 | 本地演示表单 / 测试站注册 | 见原仓库 README |

每个站点的详细流程、凭据语义和注意事项见 [docs/SITE_ADAPTERS.md](docs/SITE_ADAPTERS.md)。批量调度说明见 [docs/BATCH_SCHEDULER.md](docs/BATCH_SCHEDULER.md)。

## 快速使用

```bash
git clone https://github.com/610587305hz-gif/RegisterHub.git
cd RegisterHub
pip install -r requirements.txt
python main.py --list                         # 查看已装载适配器
python main.py --run echopai --count 1        # 单号闭环
python main.py --run tensor_art --count N     # 单线程批量
```

运行真实站点前：

1. 从 `config.example.json` 生成自己的 `config.json`（已忽略，不提交）。
2. 设置 `mail.provider=builtin`、`browser.proxy_mode=builtin`、`batch.enabled=true`。
3. 在内置邮箱池导入可用邮箱，在内置代理池导入多个独立出口并验活。
4. 默认单线程；如果代理池没有可用条目，批次会进入 `proxy_wait`，配置好再重跑即可。

也可以按上游 README 的说明启动 Web 工作台：

```bash
python main.py --web --open
# http://127.0.0.1:18886
```

## 安全与本地数据

- `results/`、`config.json`、`.env`、`*.db`、`.tools/`、`outlook-auto-register/` 已忽略；它们可能包含真实账号、邮箱、代理或 API key，**不要提交**。
- 不要把完整邮箱、密码、JWT、API key 贴进 issue、提交或日志。
- 写入账号台账请使用 `StandardRunner.save_success` 或现有锁；外部批量改写前先备份并核对行数。
- 本 fork 保留原项目的 Apache-2.0 [LICENSE](LICENSE)。
- 全量测试：`python -m pytest -q`（同步前 336 passed）。

变更细节和提交摘要见 [FORK_NOTES.md](FORK_NOTES.md)。
