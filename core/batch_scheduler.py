"""Persistent state helpers for the single-thread batch scheduler.

The open-source edition deliberately runs accounts one at a time.  This
module makes a batch restart-safe and lets it rotate through the built-in
proxy pool without introducing concurrent browser workers.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.locks import atomic_write_text_safe


BATCH_DEFAULTS: Dict[str, Any] = {
    "retry_limit": 2,
    "max_consecutive_failures": 3,
    "proxy_cooldown_s": 600,
    "circuit_cooldown_s": 600,
    "proxy_failure_threshold": 1,
}


def batch_options(config: Dict[str, Any]) -> Dict[str, int]:
    raw = config.get("batch") if isinstance(config.get("batch"), dict) else {}

    def _int(key: str, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(raw.get(key, BATCH_DEFAULTS[key]))))
        except (TypeError, ValueError):
            return int(BATCH_DEFAULTS[key])

    return {
        "retry_limit": _int("retry_limit", 0, 20),
        "max_consecutive_failures": _int("max_consecutive_failures", 1, 100),
        "proxy_cooldown_s": _int("proxy_cooldown_s", 0, 86400),
        "circuit_cooldown_s": _int("circuit_cooldown_s", 0, 86400),
        "proxy_failure_threshold": _int("proxy_failure_threshold", 1, 100),
    }


def state_path(output_dir: str | Path, site: str) -> Path:
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(site or "site")).strip("._") or "site"
    return Path(output_dir) / "batch_state" / f"{slug}.json"


def load_batch_state(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("site"):
        raise ValueError("invalid batch state")
    return data


def save_batch_state(path: Path, state: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    atomic_write_text_safe(path, json.dumps(state, ensure_ascii=False, indent=2))


def new_batch_state(site: str, target_count: int) -> Dict[str, Any]:
    now = time.time()
    return {
        "version": 1,
        "batch_id": f"{site}-{int(now)}",
        "site": site,
        "target_count": max(1, int(target_count)),
        "success_count": 0,
        "attempts_total": 0,
        "failed_attempts": 0,
        "consecutive_failures": 0,
        "status": "running",
        "last_error": "",
        "created_at": now,
        "updated_at": now,
        "circuit_until": 0.0,
    }


class NoProxyCandidate(RuntimeError):
    """No usable proxy: either none is configured or all are cooling down."""


class ProxyRotator:
    """Least-recently-used rotation with persistent short-circuit cooldown.

    A proxy that fails is put into cooldown for ``proxy_cooldown_s``.  Once
    the cooldown expires it automatically becomes a candidate again.  The
    cooldown state lives beside the batch state, so a restarted process
    observes the same decision.
    """

    def __init__(self, output_dir: str | Path, config: Dict[str, Any]):
        self.output_dir = Path(output_dir)
        self.config = config
        self.opts = batch_options(config)
        self.residential_only = bool((config.get("proxy") or {}).get("residential_only", False))
        self.state_file = self.output_dir / "proxy_rotation_state.json"
        self._state = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                    return data
            except Exception:
                pass
        return {"version": 1, "entries": {}}

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self._state["updated_at"] = time.time()
        atomic_write_text_safe(self.state_file, json.dumps(self._state, ensure_ascii=False, indent=2))

    def _record(self, entry_id: str) -> Dict[str, Any]:
        entries = self._state.setdefault("entries", {})
        rec = entries.get(entry_id)
        if not isinstance(rec, dict):
            rec = {}
            entries[entry_id] = rec
        return rec

    def acquire(self) -> Dict[str, Any]:
        """Choose the least-recently-used healthy proxy and mark it used."""
        from core.proxy_builtin import get_builtin_proxy_store

        store = get_builtin_proxy_store(self.output_dir / "builtin_proxies.db")
        entries = store.list_runtime_entries(browser_only=True, auto_replenish=True)
        if self.residential_only:
            entries = [
                e for e in entries
                if e.get("residential") or e.get("kind") == "residential_gateway"
            ]
        if not entries:
            raise NoProxyCandidate("内置代理池没有可用且浏览器兼容的代理；请先在代理池导入/验活")

        now = time.time()
        candidates = []
        cooling = []
        for position, entry in enumerate(entries):
            rec = self._record(str(entry.get("id")))
            until = float(rec.get("cooldown_until") or 0.0)
            if until > now:
                cooling.append(until)
                continue
            candidates.append((
                float(rec.get("last_used_at") or 0.0),
                -float(entry.get("score") or 0.0),
                position,
                entry,
            ))
        if not candidates:
            remain = max(1, int(min(cooling) - now)) if cooling else 0
            raise NoProxyCandidate(f"全部 {len(entries)} 个可用代理都在冷却中，最早约 {remain} 秒后恢复")

        _, _, _, picked = min(candidates, key=lambda row: row[:3])
        entry_id = str(picked.get("id"))
        self._record(entry_id)["last_used_at"] = now
        self._save()

        if picked.get("kind") == "residential_gateway":
            fresh = store.materialize_gateway_by_id(int(picked["id"]))
            if fresh:
                picked = fresh
        pw = picked.get("playwright_proxy")
        if not isinstance(pw, dict) or not pw.get("server"):
            raise NoProxyCandidate("选中的代理缺少 Playwright 配置")
        label = f"builtin:{picked.get('label') or picked.get('id')} ({picked.get('masked_url') or pw['server']})"
        return {
            "id": picked.get("id"),
            "playwright_proxy": pw,
            "label": label,
            "masked_url": picked.get("masked_url") or pw["server"],
        }

    def report(self, entry_id: Any, *, ok: bool, error: str = "") -> None:
        rec = self._record(str(entry_id))
        now = time.time()
        if ok:
            rec.update({
                "failures": 0,
                "cooldown_until": 0.0,
                "last_error": "",
                "last_success_at": now,
            })
        else:
            failures = int(rec.get("failures") or 0) + 1
            rec["failures"] = failures
            rec["last_failure_at"] = now
            rec["last_error"] = str(error or "attempt failed")[:240]
            if failures >= int(self.opts["proxy_failure_threshold"]):
                rec["cooldown_until"] = now + float(self.opts["proxy_cooldown_s"])
                rec["failures"] = 0
        self._save()
