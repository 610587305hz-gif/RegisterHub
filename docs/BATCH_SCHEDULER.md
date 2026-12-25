# 单线程批量调度（邮箱池 + 代理池）

本版新增的是**单线程串行批量**：一次运行可以连续完成多个账号，但同一时刻仍只开一个浏览器、只处理一个账号。

## 快速使用

1. 在「邮箱池 → 内置邮箱池」导入多个可用邮箱，并验活。
2. 在「代理池 → 内置代理池」导入多个可用代理，并验活。
3. 配置 `mail.provider = "builtin"`、`browser.proxy_mode = "builtin"`、`batch.enabled = true`。
4. 在 Web「Site Fleet」选择站点，把数量设为 N，点一次 Run；或运行：

   ```bash
   python main.py --run <site> --count 10
   ```

如果目标站点使用本站适配器并且需要自动确认（例如 `sichang`），还应保持 `defaults.auto_confirm = true`。

## 邮箱调度

- 每个账号从邮箱池租一个邮箱（默认租约 15 分钟）。
- 优先 `valid`，其次 `use_count` 少的，再按入库顺序；已被租出的邮箱不会同时使用。
- 成功后邮箱留在池中供查看收件箱，但同一站点不会再次拿它注册。
- `accounts_meta.json` 新增 `by_site`：

  ```json
  {
    "by_site": {
      "sichang": {
        "shared@example.com": {"created_at": "...", "username": "user_a"}
      },
      "another_site": {
        "shared@example.com": {"created_at": "...", "username": "user_b"}
      }
    }
  }
  ```

- 不同站点可以复用同一邮箱；限制是「同一个邮箱在同一站点只能注册一次」。

## 代理调度

- 本次改动了单账号路径：批量为每个账号单独选择一个代理，启动独立浏览器。
- 选择顺序是“最近最少使用”，同等条件下分数高的优先；成功后继续轮换。
- 某代理的一次失败会按 `batch.proxy_failure_threshold` 计入熔断；达到阈值后进入
  `batch.proxy_cooldown_s` 秒冷却。冷却结束后自动重新成为候选。
- 如果全部代理都在冷却，批次进入 `proxy_wait`，状态会保存；冷却后再运行即可继续。

## 自动重试、熔断与恢复

- 进度文件：`results/batch_state/<site>.json`。
- `batch.retry_limit=2` 表示本轮每个未完成账号平均最多尝试 3 次；失败会切换代理再试。
- `batch.max_consecutive_failures=3` 表示连续 3 次失败后打开批次熔断。
- 熔断后保存状态，`batch.circuit_cooldown_s=600` 秒内重跑不会发起新尝试；冷却后重跑同一命令会从成功数继续，不从头开始。
- 浏览器崩溃或进程被中断后，重跑同一命令也会从 `success_count` 继续。
- 批次完成后再次运行相同命令会开始一个新批次；站点成功数记录仍留在台账中。

## 当前边界

- 仍是单线程，不提供并发批量。
- 一次命令/一次 Web 运行对应一个站点；A 站与 B 站各点一次、各自填写数量即可，不需要点 N 次。
- 代理池中没有可用代理时会暂停，不会静默退回直连。
