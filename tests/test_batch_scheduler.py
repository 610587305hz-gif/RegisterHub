"""Tests for the persistent single-thread batch scheduler."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from core import runner as runner_mod
from core.proxy_builtin import BuiltinProxyStore
from core.runner import StandardRunner


class _FakePage:
    def set_default_timeout(self, _timeout):
        return None

    def close(self):
        return None


class _FakeContext:
    def new_page(self):
        return _FakePage()

    def close(self):
        return None


class _FakeBrowser:
    def new_context(self, **_kwargs):
        return _FakeContext()

    def close(self):
        return None


class _FakePW:
    def __enter__(self):
        return SimpleNamespace()

    def __exit__(self, *_args):
        return False


def _install_fakes(monkeypatch):
    seen_proxies = []

    def fake_launch(self, _p):
        seen_proxies.append(self._forced_proxy.get("id") if self._forced_proxy else None)
        return _FakeBrowser()

    monkeypatch.setattr(StandardRunner, "_launch_browser", fake_launch)
    monkeypatch.setattr(runner_mod, "sync_playwright", lambda: _FakePW())
    return seen_proxies


def _runner_config(tmp_path, **batch_overrides):
    batch = {
        "enabled": True,
        "retry_limit": 2,
        "max_consecutive_failures": 3,
        "proxy_cooldown_s": 600,
        "circuit_cooldown_s": 600,
        "proxy_failure_threshold": 1,
    }
    batch.update(batch_overrides)
    return {
        "output_dir": str(tmp_path / "results"),
        "browser": {
            "headless": True,
            "enable_stealth": False,
            "allow_private_targets": True,
            "proxy_mode": "builtin",
        },
        "batch": batch,
        "defaults": {"delay_between_s": 0},
    }


def _add_proxies(tmp_path):
    store = BuiltinProxyStore(tmp_path / "results" / "builtin_proxies.db")
    store.import_static_proxies("http://127.0.0.1:18001\nhttp://127.0.0.1:18002")
    return store


def test_batch_success_rotates_proxies_and_persists_site_ledger(tmp_path, monkeypatch):
    _add_proxies(tmp_path)
    seen = _install_fakes(monkeypatch)

    class _OkAdapter:
        site_name = "batch_ok_site"
        n = 0

        def __init__(self, page, context, config):
            self.account_data = {}

        def run(self):
            type(self).n += 1
            self.account_data = {
                "email": f"batch{type(self).n}@example.test",
                "password": "pw",
                "username": f"batch{type(self).n}",
            }
            return True

    runner = StandardRunner(_runner_config(tmp_path))
    assert runner.execute_adapter(_OkAdapter, count=3) == 3
    assert seen == [1, 2, 1], "least-recently-used rotation should cycle across proxies"

    state_file = tmp_path / "results" / "batch_state" / "batch_ok_site.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["status"] == "completed"
    assert state["success_count"] == 3 and state["target_count"] == 3
    assert state["consecutive_failures"] == 0

    meta = json.loads((tmp_path / "results" / "accounts_meta.json").read_text(encoding="utf-8"))
    assert set(meta["by_site"]["batch_ok_site"]) == {
        "batch1@example.test", "batch2@example.test", "batch3@example.test",
    }


def test_batch_failure_rotates_proxy_and_retries_without_counting_failure(tmp_path, monkeypatch):
    _add_proxies(tmp_path)
    seen = _install_fakes(monkeypatch)

    class _FailOnceAdapter:
        site_name = "batch_retry_site"
        n = 0

        def __init__(self, page, context, config):
            self.account_data = {}

        def run(self):
            type(self).n += 1
            if type(self).n == 1:
                return False
            self.account_data = {
                "email": f"retry{type(self).n}@example.test",
                "password": "pw",
                "username": f"retry{type(self).n}",
            }
            return True

    runner = StandardRunner(_runner_config(tmp_path, retry_limit=1))
    assert runner.execute_adapter(_FailOnceAdapter, count=2) == 2
    assert seen == [1, 2, 2]
    state = json.loads(
        (tmp_path / "results" / "batch_state" / "batch_retry_site.json").read_text(encoding="utf-8")
    )
    assert state["status"] == "completed"
    assert state["success_count"] == 2 and state["failed_attempts"] == 1

    pstate = json.loads((tmp_path / "results" / "proxy_rotation_state.json").read_text(encoding="utf-8"))
    assert pstate["entries"]["1"]["cooldown_until"] > time.time()
    assert pstate["entries"]["2"]["failures"] == 0


def test_batch_circuit_opens_then_resumes_after_cooldown(tmp_path, monkeypatch):
    _add_proxies(tmp_path)
    _install_fakes(monkeypatch)

    class _RecoverAfterTwoFailures:
        site_name = "batch_circuit_site"
        n = 0

        def __init__(self, page, context, config):
            self.account_data = {}

        def run(self):
            type(self).n += 1
            if type(self).n <= 2:
                return False
            self.account_data = {
                "email": "recovered@example.test",
                "password": "pw",
                "username": "recovered",
            }
            return True

    runner = StandardRunner(
        _runner_config(
            tmp_path,
            retry_limit=5,
            max_consecutive_failures=2,
            circuit_cooldown_s=600,
            proxy_cooldown_s=600,
        )
    )
    assert runner.execute_adapter(_RecoverAfterTwoFailures, count=1) == 0
    state_path = tmp_path / "results" / "batch_state" / "batch_circuit_site.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "circuit_open"
    assert _RecoverAfterTwoFailures.n == 2

    # Re-running during the circuit cooldown must not launch another attempt.
    assert runner.execute_adapter(_RecoverAfterTwoFailures, count=1) == 0
    assert _RecoverAfterTwoFailures.n == 2

    # Simulate cooldown expiry and verify the same command resumes and completes.
    state["circuit_until"] = 0
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    pstate_path = tmp_path / "results" / "proxy_rotation_state.json"
    pstate = json.loads(pstate_path.read_text(encoding="utf-8"))
    for rec in pstate["entries"].values():
        rec["cooldown_until"] = 0
    pstate_path.write_text(json.dumps(pstate, ensure_ascii=False, indent=2), encoding="utf-8")

    assert runner.execute_adapter(_RecoverAfterTwoFailures, count=1) == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "completed"
    assert state["success_count"] == 1
    assert _RecoverAfterTwoFailures.n == 3


def test_account_meta_keeps_site_scoped_email_usage(tmp_path):
    runner = StandardRunner({"output_dir": str(tmp_path / "results")})
    account_a = {"email": "shared@example.test", "password": "pw-a", "username": "shared_a"}
    account_b = {"email": "shared@example.test", "password": "pw-b", "username": "shared_b"}
    runner.save_success(account_a, site_name="site_a")
    runner.save_success(account_b, site_name="site_b")
    meta = json.loads((tmp_path / "results" / "accounts_meta.json").read_text(encoding="utf-8"))
    assert set(meta["by_site"]) == {"site_a", "site_b"}
    assert "shared@example.test" in meta["by_site"]["site_a"]
    assert "shared@example.test" in meta["by_site"]["site_b"]
    assert meta["by_site"]["site_a"]["shared@example.test"]["username"] == "shared_a"
    # Legacy field remains available for existing consumers.
    assert meta["by_email"]["shared@example.test"]["site"] == "site_b"

    from core.exporter import parse_accounts_file

    parsed = parse_accounts_file(tmp_path / "results" / "accounts.txt")
    assert [(row["email"], row["site"]) for row in parsed] == [
        ("shared@example.test", "site_a"),
        ("shared@example.test", "site_b"),
    ]
