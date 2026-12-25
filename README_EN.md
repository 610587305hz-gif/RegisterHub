# RegisterHub (personal fork)

This repository is a personal fork of [waw666waw666/RegisterHub](https://github.com/waw666waw666/RegisterHub), based on commit `393435d` (2026-12-23). The complete project documentation remains upstream:

- [Upstream README (English, pinned to 393435d)](https://github.com/waw666waw666/RegisterHub/blob/393435d/README_EN.md)
- [Upstream README (Chinese, pinned to 393435d)](https://github.com/waw666waw666/RegisterHub/blob/393435d/README.md)
- [Fork changes and provenance](FORK_NOTES.md)

## What this fork adds

- **Single-threaded batch scheduling**: persistent per-site batch state, bounded retries, circuit breaker, cooldown and resume with `--count N`.
- **Proxy rotation**: least-recently-used proxy selection with per-attempt failure cooldown; pauses with `proxy_wait` instead of silently going direct.
- **New site adapters**: Tensor.art, EchoPai and Sichang, each with unit tests and a live single-account run.
- **Per-site account metadata** (`accounts_meta.by_site`) so one mailbox can be used on different sites without site attribution collisions.
- **Mail reliability**: Outlook INBOX + Junk reading; resumable temporary mailbox backends; HTML link preservation.
- **Tensor.art operations skill**: [skills/tensorart-account-ops.md](skills/tensorart-account-ops.md).

## Site adapters

| Site | Entry | Login / verification | `accounts.txt` column 4 |
| --- | --- | --- | --- |
| `tensor_art` | https://tensor.art/ | Email magic link only | `ta_token_prod` 30-day session JWT |
| `echopai` | https://app.echopai.com/terminal | Email + password → 6-digit email code | `eps_live_…` API key |
| `sichang` | https://sichang.xyz/register | Email + password + verification link + Turnstile | Identity/session proof |
| `demo_site` / `automation_exercise` | Built-in demo / benchmark | Offline form / benchmark site | See upstream README |

Detailed flows, credential semantics and caveats: [docs/SITE_ADAPTERS.md](docs/SITE_ADAPTERS.md). Batch scheduling: [docs/BATCH_SCHEDULER.md](docs/BATCH_SCHEDULER.md).

## Mailbox and proxy pools (personal setup)

The maintainer of this fork runs a **purchased mailbox pool + local Clash Verge split routing**. Neither external service is part of this repository or its upstream, and neither is a sponsorship claim; verify their pricing, terms and stability yourself.

### Mailbox pool: purchased from meiemail.top

- Source: [meiemail.top](https://www.meiemail.top/). After purchase, import the mailbox data into the built-in pool: run `python main.py --web --open`, open **Mailbox → Built-in mailbox pool**, preview the import and run liveness checks.
- Accepts mixed paste with auto-detection as well as explicit formats: Outlook four-part `email----password----client_id----refresh_token` (also reversed and three-part without password), generic IMAP `email----app-password----imap.host[:993]`, and iCloud relay link `email----https://…`.
- Set `mail.provider="builtin"` in `config.json`. During a batch, each account leases one mailbox from the pool, preferring `valid` entries with low use counts. Failed runs release the lease; successful accounts are written to the ledger. The same mailbox is not reused on the same site (`accounts_meta.by_site`) but may be reused on another site.
- The pool lives in `results/builtin_mail.db` (local SQLite + encryption). It can contain real credentials, is git-ignored, and **must not be committed**.

### Proxy pool: local Clash Verge split routing, subscription from tagss.pro

- Subscription source: [tagss.pro](https://tagss.pro/). Import it into Clash Verge on this machine and enable split routing. This fork stores no subscription URL, node password or subscription account.
- **One port is not multiple exits.** Clash Verge's mixed port (commonly `127.0.0.1:7897`) is one shared endpoint; switching its node still leaves just one pool entry. For real rotation, create a **separate local HTTP listener per node** in the Clash Verge config (`type: http`, `listen: 127.0.0.1`, distinct port, `proxy: <node name>`). This setup used 42 listeners (ports 17891–17932), then imported `http://127.0.0.1:<port>` entries into the proxy pool and health-checked them.

  ```yaml
  listeners:
    - name: registerhub-01
      type: http
      listen: 127.0.0.1
      port: 17891
      proxy: "<replace with a Clash node name>"
  ```

  Copy the block for other nodes with distinct `port` and `proxy` values, reload Clash, and confirm the ports listen. On this machine 42 entries were imported and 38 passed liveness probing; failures were marked unavailable.
- Set `browser.proxy_mode="builtin"` in `config.json`. Each batch attempt chooses a proxy by least-recently-used and puts a failed entry into cooldown. If nothing is available the batch enters `proxy_wait` instead of silently going direct.
- Do not enable both the shared `7897` listener and a per-node listener that points to the same node; they may share the same exit. Disable the old shared entry in the pool. After Clash Verge exits or reloads its config, local listeners may stop listening — check the ports and nodes before reuse, and re-import/probe if needed.
- Pool data lives in `results/builtin_proxies.db`; retry, cooldown and resume semantics are in [docs/BATCH_SCHEDULER.md](docs/BATCH_SCHEDULER.md).

## Quick start

```bash
git clone https://github.com/610587305hz-gif/RegisterHub.git
cd RegisterHub
pip install -r requirements.txt
python main.py --list                         # list loaded adapters
python main.py --run echopai --count 1        # one account, end-to-end
python main.py --run tensor_art --count N     # serial batch
```

Before using a live site: create `config.json` from `config.example.json`; set `mail.provider=builtin`, `browser.proxy_mode=builtin` and `batch.enabled=true`; prepare and health-check both pools as described above. The runner is single-threaded by default.

## Safety and local data

- `results/`, `config.json`, `.env`, `*.db`, `.tools/` and `outlook-auto-register/` are ignored and may contain real accounts, mailboxes, proxies or API keys. **Never commit them.**
- Do not paste complete emails, passwords, JWTs or API keys into issues, commits or logs.
- Use `StandardRunner.save_success` (with the existing lock) for ledger writes; back up and verify row counts before external batch rewrites.
- This fork preserves the upstream Apache-2.0 [LICENSE](LICENSE).
- Full tests: `python -m pytest -q` (336 passed before sync).

See [FORK_NOTES.md](FORK_NOTES.md) for change details and commit summary.
