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

## 邮箱池与代理池（个人使用方式）

这个 fork 维护者的实际环境是**购买邮箱 + 本机 Clash Verge 分流**。下面提到的两个服务都不是本仓库或上游的一部分，也不是赞助声明；价格、条款与稳定性请自行确认。

### 邮箱池：从 meiemail.top 购买

- 邮箱来源：[meiemail.top](https://www.meiemail.top/)；购买邮箱后把数据导入内置邮箱池。打开 `python main.py --web --open`，进入「邮箱池」→「内置邮箱池」，先预览导入，再执行验活。
- 支持智能自动识别混合粘贴，也支持显式模板：Outlook 四段式 `邮箱----密码----client_id----refresh_token`（以及反序、三段无密码）、通用 IMAP `邮箱----授权码/密码----imap.host[:993]`、iCloud 接码链接 `邮箱----https://…`。
- `config.json` 里设置 `mail.provider="builtin"`。批量运行时每个账号从池中租一个邮箱，优先 `valid`、租用次数少的；失败会释放租约，成功会写入台账；同一邮箱在同一站点不会重复使用（`accounts_meta.by_site`），换站可以复用。
- 邮箱池数据位于 `results/builtin_mail.db`（本地 SQLite + 加密），可能包含真实凭据，已被忽略，**不要提交**。

### 代理池：本机 Clash Verge 分流，订阅来自 tagss.pro

- 订阅来源：[tagss.pro](https://tagss.pro/)。把订阅导入本机 Clash Verge 并启用分流；本 fork 不保存订阅链接、节点密码或订阅账号。
- **一个端口不是多个出口**：Clash Verge 的混合端口（常见 `127.0.0.1:7897`）只是一个共享入口，切换节点仍然只算一条池条目。要真正轮换，需要在 Clash Verge 配置中给不同节点建**各自独立的本地 HTTP listener**（`type: http`、`listen: 127.0.0.1`、不同端口、`proxy: <节点名>`）；本机当时配置了 42 个（17891–17932），再把 `http://127.0.0.1:<port>` 逐条导入「代理池」并测活。

  ```yaml
  listeners:
    - name: registerhub-01
      type: http
      listen: 127.0.0.1
      port: 17891
      proxy: "<替换为 Clash 中的节点名>"
  ```

  其余节点复制这段，改成不同的 `port` 和 `proxy`；重载 Clash 配置后确认端口在监听。本机按此方式导入 42 条，测活 38 条可用，其余标记为 unavailable。
- `config.json` 里设置 `browser.proxy_mode="builtin"`。批次每次尝试按“最少最近使用”选一个代理；失败会记录并进入冷却。没有可用条目时批次会进入 `proxy_wait`，不会静默直连。
- 不要同时启用共享的 `7897` 和指向同一节点的 listener（两者可能是同一出口）；重复的旧共享入口可以在代理池中禁用。Clash Verge 退出或重载配置后，这些本地 listener 可能不再监听，改用前先确认端口和节点，必要时重新导入并测活。
- 代理池数据位于 `results/builtin_proxies.db`；重试、冷却与恢复机制见 [docs/BATCH_SCHEDULER.md](docs/BATCH_SCHEDULER.md)。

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
3. 按上面的邮箱池/代理池说明准备并测活双池。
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
