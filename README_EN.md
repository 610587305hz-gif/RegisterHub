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

## Quick start

```bash
git clone https://github.com/610587305hz-gif/RegisterHub.git
cd RegisterHub
pip install -r requirements.txt
python main.py --list                         # list loaded adapters
python main.py --run echopai --count 1        # one account, end-to-end
python main.py --run tensor_art --count N     # serial batch
```

Before using a live site: create `config.json` from `config.example.json`; set `mail.provider=builtin`, `browser.proxy_mode=builtin` and `batch.enabled=true`; fill the built-in mailbox and proxy pools and check them. The runner is single-threaded by default.

## Safety and local data

- `results/`, `config.json`, `.env`, `*.db`, `.tools/` and `outlook-auto-register/` are ignored and may contain real accounts, mailboxes, proxies or API keys. **Never commit them.**
- Do not paste complete emails, passwords, JWTs or API keys into issues, commits or logs.
- Use `StandardRunner.save_success` (with the existing lock) for ledger writes; back up and verify row counts before external batch rewrites.
- This fork preserves the upstream Apache-2.0 [LICENSE](LICENSE).
- Full tests: `python -m pytest -q` (336 passed before sync).

See [FORK_NOTES.md](FORK_NOTES.md) for change details and commit summary.
