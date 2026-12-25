"""
Standard Single-Thread Runner.
Manages browser lifecycle, logging, failure snapshot capture, and account ledger exports.
"""
import json
import os
import sys
import time
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Type, Optional, Tuple
from playwright.sync_api import sync_playwright, Page
from core.locks import atomic_write_text_safe, interprocess_file_lock

_ORIG_PLAYWRIGHT_SYNC = sync_playwright

try:
    from patchright.sync_api import sync_playwright as _patchright_sync_playwright
    HAS_PATCHRIGHT = True
except ImportError:
    _patchright_sync_playwright = None
    HAS_PATCHRIGHT = False


def resolve_browser_engine(stealth_backend: str = "auto", use_chrome_channel: bool = True, cdp_endpoint: Optional[str] = None):
    """Resolve sync_playwright factory, preferring Patchright (zero Runtime.enable) when installed."""
    # Respect unit-test monkeypatches on core.runner.sync_playwright
    if sync_playwright is not _ORIG_PLAYWRIGHT_SYNC:
        return "playwright", sync_playwright
    eff = (os.environ.get("REGISTERHUB_BROWSER_BACKEND") or stealth_backend or "auto").strip().lower()
    if eff == "playwright" or cdp_endpoint:
        return "playwright", sync_playwright
    if eff in ("auto", "patchright") and HAS_PATCHRIGHT and _patchright_sync_playwright is not None:
        if eff == "patchright" or use_chrome_channel:
            return "patchright", _patchright_sync_playwright
    return "playwright", sync_playwright

from core.adapter import BaseSiteAdapter
from core.stealth import apply_stealth_to_context, connect_fingerprint_browser


# ANSI Color formatting
C_GREEN = "\033[92m"
C_YELLOW = "\033[93m"
C_RED = "\033[91m"
C_CYAN = "\033[96m"
C_RESET = "\033[0m"


def _resolve_adapter_site_name(adapter_cls: Type[BaseSiteAdapter]) -> str:
    """Resolve canonical site adapter slug for ledger attribution."""
    explicit = str(getattr(adapter_cls, "site_name", "") or "").strip().lower()
    if explicit:
        return explicit.replace("-", "_")
    mod = str(getattr(adapter_cls, "__module__", "") or "").strip()
    if mod:
        stem = mod.rsplit(".", 1)[-1].strip().lower()
        if stem and stem not in ("__main__", "adapter", "runner"):
            return stem.replace("-", "_")
    return str(getattr(adapter_cls, "__name__", "") or "unknown").strip().lower()


class ResidentialProxyUnavailableError(RuntimeError):
    """Raised when proxy.residential_only=True but no usable residential proxy exists (fail-closed)."""


def _select_runtime_entries(entries: list[dict], *, residential_only: bool = False) -> list[dict]:
    """住宅硬过滤：开启后只留住宅条目；一个都没有就报错，绝不静默改用机房 IP。

    prefer/sort 只能改变顺序，救不了「机房 IP 在目标站 100% 403」这种站；
    实测某站住宅出口可用率远高于机房，必须硬过滤。
    """
    items = list(entries or [])
    if not residential_only:
        return items
    res_only = [e for e in items if e.get("residential") or e.get("kind") == "residential_gateway"]
    if not res_only:
        raise ResidentialProxyUnavailableError("residential_only=true 但内置代理池没有住宅条目；拒绝改用机房 IP")
    return res_only


class StandardRunner:
    """Manages automation execution, failure snapshots, and ledger recording."""

    def __init__(self, config: Dict[str, Any], cdp_endpoint: Optional[str] = None):
        self.config = config
        browser_cfg = config.get("browser", {}) or {}
        env_headless = os.environ.get("RH_OVERRIDE_HEADLESS", "").strip().lower()
        if env_headless in ("1", "true", "yes"):
            self.headless = True
        elif env_headless in ("0", "false", "no"):
            self.headless = False
        else:
            self.headless = browser_cfg.get("headless", False)
        env_email = os.environ.get("RH_OVERRIDE_EMAIL", "").strip()
        if env_email:
            self.config = dict(self.config)
            self.config["email"] = env_email
        self.slow_mo = max(0, int(browser_cfg.get("slow_mo", 0) or 0))
        self.timeout_ms = max(5000, int(browser_cfg.get("timeout", 30000) or 30000))
        self.enable_stealth = browser_cfg.get("enable_stealth", True)
        self.use_chrome_channel = browser_cfg.get("use_chrome_channel", True)
        self.stealth_backend = str(browser_cfg.get("stealth_backend", "auto") or "auto")
        proxy_cfg = config.get("proxy") if isinstance(config.get("proxy"), dict) else {}
        self.residential_only = bool(proxy_cfg.get("residential_only", False))
        raw_proxy_mode = str(proxy_cfg.get("mode") or browser_cfg.get("proxy_mode") or "").strip().lower()
        if raw_proxy_mode in ("direct", "proxy", "builtin"):
            self.proxy_mode = raw_proxy_mode
        elif self.residential_only:
            self.proxy_mode = "builtin"
        else:
            self.proxy_mode = "proxy" if browser_cfg.get("proxy") else "direct"
        self.proxy_server = browser_cfg.get("proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
        self.cdp_endpoint = cdp_endpoint or browser_cfg.get("cdp_endpoint")
        self.output_dir = Path(config.get("output_dir", "./results"))
        self.snapshot_dir = self.output_dir / "snapshots"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.success_file = self.output_dir / "accounts.txt"
        self.meta_file = self.output_dir / "accounts_meta.json"
        self.failed_file = self.output_dir / "failed.txt"
        self._batch_child = False
        self._forced_proxy = None
        self.last_task_reason = ""
        self.last_task_success = False

    def log(self, level: str, msg: str):
        timestamp = datetime.now().strftime("%H:%M:%S")
        lvl = level.lower()
        if lvl == "success":
            tag = f"{C_GREEN}[SUCCESS]{C_RESET}"
        elif lvl == "warn":
            tag = f"{C_YELLOW}[WARN]{C_RESET}"
        elif lvl == "error":
            tag = f"{C_RED}[ERROR]{C_RESET}"
        else:
            tag = f"{C_CYAN}[INFO]{C_RESET}"
        print(f"[{timestamp}] {tag} {msg}")

    def capture_snapshot(self, page: Page, name_prefix: str = "failure") -> Optional[Path]:
        """Capture high-resolution screenshot for blackbox post-mortem review."""
        try:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            shot_path = self.snapshot_dir / f"{name_prefix}_{ts}.png"
            page.screenshot(path=str(shot_path), full_page=False)
            self.log("info", f"Visual snapshot preserved: {shot_path.resolve()}")
            return shot_path
        except Exception as e:
            self.log("warn", f"Could not capture snapshot: {e}")
            return None

    def _record_account_meta(self, email: str, api_key: str, site_name: str, username: str = "") -> None:
        clean_site = str(site_name or "").strip().lower()
        clean_email = str(email or "").strip().lower()
        if not clean_site or not clean_email:
            return
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with interprocess_file_lock(self.meta_file):
            data: Dict[str, Any] = {"by_key": {}, "by_email": {}, "by_site": {}}
            if self.meta_file.exists():
                try:
                    raw = json.loads(self.meta_file.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        self.log("error", f"Corrupt accounts_meta.json (non-dict), skipping overwrite: {self.meta_file}")
                        return
                    data["by_key"] = dict(raw.get("by_key") or {}) if isinstance(raw.get("by_key"), dict) else {}
                    data["by_email"] = dict(raw.get("by_email") or {}) if isinstance(raw.get("by_email"), dict) else {}
                    data["by_site"] = dict(raw.get("by_site") or {}) if isinstance(raw.get("by_site"), dict) else {}
                except Exception as exc:
                    self.log("error", f"Corrupt accounts_meta.json, refusing to overwrite ({exc})")
                    return
            entry = {"site": clean_site, "created_at": now_ts}
            if username:
                entry["username"] = str(username).strip()
            data["by_email"][clean_email] = entry
            site_map = data["by_site"].get(clean_site)
            if not isinstance(site_map, dict):
                site_map = {}
                data["by_site"][clean_site] = site_map
            site_map[clean_email] = {"created_at": now_ts}
            if username:
                site_map[clean_email]["username"] = str(username).strip()
            if api_key:
                data["by_key"][f"{clean_email}|{api_key}"] = entry
            atomic_write_text_safe(self.meta_file, json.dumps(data, ensure_ascii=False, indent=2))

    def save_success(self, account: Dict[str, Any], site_name: str = ""):
        api_key = str(account.get("api_key", "") or "").strip()
        password = str(account.get("password", "") or "")
        extra = f"----{api_key}" if api_key and api_key != password else ""
        email = str(account.get("email", "") or "")
        line = f"{email}----{password}----{account.get('username', '')}{extra}\n"
        with interprocess_file_lock(self.success_file):
            with open(self.success_file, "a", encoding="utf-8") as f:
                f.write(line)
        eff_site = str(site_name or account.get("site") or "").strip().lower()
        if eff_site:
            self._record_account_meta(
                email, api_key if extra else "", eff_site,
                str(account.get("username", "") or ""),
            )
        self.log("success", f"Credential saved to {self.success_file}")

    def save_failed(
        self,
        reason: str,
        account: Dict[str, Any],
        snapshot_path: Optional[Path] = None,
        site_name: str = "",
    ):
        snap_info = f" | Snapshot: {snapshot_path.name}" if snapshot_path else ""
        eff_site = str(site_name or account.get("site") or "").strip().lower()
        site_info = f" | Site: {eff_site}" if eff_site else ""
        line = f"{datetime.now().isoformat()} | {reason} | {account}{snap_info}{site_info}\n"
        with interprocess_file_lock(self.failed_file):
            with open(self.failed_file, "a", encoding="utf-8") as f:
                f.write(line)

    def _launch_browser(self, p):
        """Launch browser with calibrated geometry (if available), stealth and genuine Chrome channel."""
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check"
        ]
        self._calibrated_zoom = None
        if not self.headless:
            try:
                from core.calibrator import DEFAULT_GEOMETRY_PATH, get_window_layout
                if DEFAULT_GEOMETRY_PATH.exists():
                    lay = get_window_layout(0, 1)
                    launch_args.extend([
                        f"--window-position={lay['x']},{lay['y']}",
                        f"--window-size={lay['width']},{lay['height']}",
                    ])
                    self._calibrated_zoom = float(lay.get("zoom", 0.85))
                else:
                    launch_args.append("--start-maximized")
            except Exception:
                launch_args.append("--start-maximized")
        else:
            launch_args.append("--start-maximized")
        
        launch_kwargs = {
            "headless": self.headless,
            "slow_mo": self.slow_mo,
            "args": launch_args,
            "ignore_default_args": ["--enable-automation"]
        }

        pw_proxy, proxy_label = self._resolve_launch_proxy()
        if pw_proxy:
            self.log("info", f"Using proxy server: {proxy_label}")
            launch_kwargs["proxy"] = pw_proxy

        # Try launching official Google Chrome first if available
        if self.use_chrome_channel:
            try:
                self.log("info", "Attempting to launch official Google Chrome (channel='chrome')...")
                return p.chromium.launch(channel="chrome", **launch_kwargs)
            except Exception as e:
                self.log("warn", f"Official Google Chrome not available ({e}), falling back to bundled Chromium.")

        return p.chromium.launch(**launch_kwargs)

    def _resolve_launch_proxy(self) -> Tuple[Optional[Dict[str, str]], str]:
        """Resolve Playwright proxy dict from built-in proxy pool or config (credentials masked in logs)."""
        from core.secrets import mask_proxy_url, proxy_url_to_playwright_dict

        forced = getattr(self, "_forced_proxy", None)
        if isinstance(forced, dict) and forced.get("playwright_proxy"):
            return forced["playwright_proxy"], str(forced.get("label") or "batch-selected proxy")

        residential_only = bool((self.config.get("proxy") or {}).get("residential_only", self.residential_only))
        if self.proxy_mode == "builtin":
            db_path = self.output_dir / "builtin_proxies.db"
            if db_path.is_file():
                try:
                    from core.proxy_builtin import get_builtin_proxy_store

                    store = get_builtin_proxy_store(db_path)
                    entries = store.list_runtime_entries(browser_only=True, auto_replenish=True)
                    entries = _select_runtime_entries(
                        entries,
                        residential_only=residential_only,
                    )
                    if entries:
                        picked = entries[0]
                        if picked.get("kind") == "residential_gateway":
                            fresh = store.materialize_gateway_by_id(int(picked["id"]))
                            if fresh:
                                picked = fresh
                        pw_dict = picked.get("playwright_proxy")
                        if isinstance(pw_dict, dict) and pw_dict.get("server"):
                            label = f"builtin:{picked.get('label') or picked.get('id')} ({picked.get('masked_url') or pw_dict['server']})"
                            return pw_dict, label
                    if residential_only:
                        raise ResidentialProxyUnavailableError("residential_only=true 但未获取到可用的住宅代理配置；拒绝降级直连")
                except ResidentialProxyUnavailableError:
                    raise
                except Exception as exc:
                    if residential_only:
                        raise ResidentialProxyUnavailableError(
                            f"residential_only=true 且内置代理池解析失败（{exc}）；拒绝降级直连或机房代理"
                        ) from exc
                    self.log("warn", f"Built-in proxy pool resolution failed ({exc}); falling back to direct/config.")
            elif residential_only:
                raise ResidentialProxyUnavailableError(
                    f"residential_only=true 但内置代理池数据库不存在（{db_path}）；拒绝降级直连"
                )
            self.log("warn", "Built-in proxy pool has no enabled browser-compatible proxy; falling back.")
        elif residential_only:
            raise ResidentialProxyUnavailableError(
                f"residential_only=true 要求使用内置代理池（proxy.mode='builtin'），当前模式为 {self.proxy_mode!r}；拒绝降级直连"
            )

        if self.proxy_mode == "direct":
            return None, ""

        if self.proxy_server:
            try:
                return proxy_url_to_playwright_dict(str(self.proxy_server)), mask_proxy_url(str(self.proxy_server))
            except Exception:
                return {"server": str(self.proxy_server)}, mask_proxy_url(str(self.proxy_server))
        return None, ""

    def _attach_context_ssrf_guard(self, context) -> None:
        """Install browser-level SSRF route & WebSocket guard blocking loopback/LAN/metadata targets."""
        route_fn = getattr(context, "route", None)
        if not callable(route_fn):
            return
        from core.net_guard import validate_public_http_url

        def _http_guard(route) -> None:
            req_url = str(getattr(route.request, "url", "") or "").strip()
            low = req_url.lower()
            if low.startswith(("data:", "about:", "blob:")):
                route.continue_()
                return
            try:
                validate_public_http_url(req_url, resolve_dns=True)
            except Exception:
                try:
                    route.abort("blockedbyclient")
                except Exception:
                    pass
                return
            route.continue_()

        try:
            route_fn("**/*", _http_guard)
        except Exception:
            pass

        ws_route_fn = getattr(context, "route_web_socket", None)
        if callable(ws_route_fn):
            def _ws_guard(ws_route) -> None:
                ws_url = str(getattr(ws_route, "url", "") or "").strip()
                check_url = ws_url
                if check_url.lower().startswith("ws://"):
                    check_url = "http://" + check_url[5:]
                elif check_url.lower().startswith("wss://"):
                    check_url = "https://" + check_url[6:]
                try:
                    validate_public_http_url(check_url, resolve_dns=True)
                except Exception:
                    try:
                        ws_route.close(code=1008, reason="Blocked by SSRF guard")
                    except Exception:
                        pass
                    return
                ws_route.connect_to_server()

            try:
                ws_route_fn("**/*", _ws_guard)
            except Exception:
                pass

    def execute_adapter(self, adapter_cls: Type[BaseSiteAdapter], count: int = 1,
                        *, record_summary: bool = True) -> int:
        batch_cfg = self.config.get("batch") if isinstance(self.config.get("batch"), dict) else {}
        if batch_cfg.get("enabled") and not getattr(self, "_batch_child", False):
            return self.execute_batch(adapter_cls, count)

        self.last_task_success = False
        self.last_task_reason = ""
        success_count = 0
        batch_started_ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        site_name = _resolve_adapter_site_name(adapter_cls)
        mode_desc = f"external CDP ({self.cdp_endpoint})" if self.cdp_endpoint else f"desktop browser (headless={self.headless})"
        engine_name, pw_factory = resolve_browser_engine(
            stealth_backend=self.stealth_backend,
            use_chrome_channel=self.use_chrome_channel,
            cdp_endpoint=self.cdp_endpoint,
        )
        self.log("info", f"Starting automation session (target count: {count}, mode: {mode_desc}, engine: {engine_name}, stealth: {self.enable_stealth})...")

        with pw_factory() as p:
            if self.cdp_endpoint:
                self.log("info", f"Connecting to external fingerprint browser at {self.cdp_endpoint}...")
                browser = connect_fingerprint_browser(p, self.cdp_endpoint)
            else:
                browser = self._launch_browser(p)

            from core.stages import (
                begin_stage_collector,
                clear_stage_collector,
                record_metric,
                snapshot_stage_ms,
                stage_timer,
            )

            initialized_ctx_ids: set[int] = set()
            try:
                for idx in range(1, count + 1):
                    self.log("info", f"=== Processing task [{idx}/{count}] ===")
                    owns_context = False
                    if self.cdp_endpoint:
                        existing_ctxs = getattr(browser, "contexts", None) or []
                        if existing_ctxs:
                            context = existing_ctxs[0]
                        else:
                            context = browser.new_context(viewport={"width": 1280, "height": 800})
                            owns_context = True
                    else:
                        context = browser.new_context(no_viewport=True)
                        owns_context = True

                    if owns_context or id(context) not in initialized_ctx_ids:
                        if not owns_context:
                            initialized_ctx_ids.add(id(context))
                        if self.enable_stealth:
                            apply_stealth_to_context(context)
                            self.log("info", "Anti-fingerprint masking scripts injected into context.")

                        if not (self.config.get("browser") or {}).get("allow_private_targets"):
                            self._attach_context_ssrf_guard(context)

                        if getattr(self, "_calibrated_zoom", None) and not self.headless:
                            try:
                                from core.calibrator import build_zoom_init_script
                                context.add_init_script(build_zoom_init_script(self._calibrated_zoom))
                            except Exception:
                                pass

                    page = None
                    adapter = None
                    task_start = time.time()
                    begin_stage_collector()
                    _task_ok = False
                    _fail_reason = ""

                    try:
                        page = context.new_page()
                        page.set_default_timeout(self.timeout_ms)
                        adapter = adapter_cls(page, context, self.config)
                        with stage_timer("attempt"):
                            ok = adapter.run()
                        _task_ok = bool(ok)
                        elapsed = round(time.time() - task_start, 2)
                        if ok:
                            self.last_task_success = True
                            self.last_task_reason = ""
                            self.log("success", f"Task [{idx}/{count}] finished successfully in {elapsed}s!")
                            self.save_success(adapter.account_data, site_name=site_name)
                            success_count += 1
                            if not self.headless:
                                time.sleep(2)
                        else:
                            snap = self.capture_snapshot(page, f"task_{idx}_failed")
                            self.log("warn", f"Task [{idx}/{count}] failed after {elapsed}s.")
                            _fail_reason = "adapter returned False"
                            self.last_task_reason = _fail_reason
                            self.save_failed("Form submission returned False", adapter.account_data, snap, site_name=site_name)
                            if not self.headless:
                                self.log("info", "Keeping window visible for 5 seconds for review...")
                                time.sleep(5)
                    except Exception as e:
                        elapsed = round(time.time() - task_start, 2)
                        snap = self.capture_snapshot(page, f"task_{idx}_exception") if page is not None else None
                        self.log("error", f"Task [{idx}/{count}] encountered exception after {elapsed}s: {e}")
                        acc_data = getattr(adapter, "account_data", {}) if adapter is not None else {}
                        _fail_reason = str(e)[:120]
                        self.last_task_reason = _fail_reason
                        self.save_failed(str(e), acc_data, snap, site_name=site_name)
                        if not self.headless:
                            self.log("info", "Keeping window visible for 6 seconds before closing...")
                            time.sleep(6)
                    finally:
                        try:
                            _email = str((getattr(adapter, "account_data", {}) or {}).get("email") or "")
                            record_metric(
                                getattr(self, "output_dir", "results"),
                                site=site_name,
                                email=_email,
                                ok=_task_ok,
                                duration_s=time.time() - task_start,
                                stage_ms=snapshot_stage_ms(),
                                reason=_fail_reason,
                            )
                        except Exception:
                            pass
                        clear_stage_collector()
                        mc = getattr(adapter, "mail_client", None) if adapter is not None else None
                        if mc is not None and callable(getattr(mc, "release", None)):
                            try:
                                mc.release()
                            except Exception:
                                pass
                        if page is not None:
                            try:
                                page.close()
                            except Exception:
                                pass
                        if owns_context:
                            initialized_ctx_ids.discard(id(context))
                            try:
                                context.close()
                            except Exception:
                                pass
                    if idx < count:
                        try:
                            delay_s = max(0.0, min(120.0, float((self.config.get("defaults") or {}).get("delay_between_s") or 0.0)))
                        except (TypeError, ValueError):
                            delay_s = 0.0
                        if delay_s > 0:
                            self.log("info", f"Waiting {delay_s:.1f}s cooldown before next account...")
                            time.sleep(delay_s)
            finally:
                try:
                    browser.close()
                except Exception:
                    pass

        self.log("info", f"Session completed. Success: {success_count}/{count}")
        if success_count > 0 and not os.environ.get("REGISTERHUB_NO_BANNER", "").strip():
            self.log(
                "info",
                "RegisterHub Community & Pro -> QQ Group: 1130324020 | Discord: https://discord.gg/6PrcSSQBUr",
            )
        if record_summary:
            try:
                from core.run_summary import record as _record_summary

                _record_summary(
                    getattr(self, "output_dir", "results"),
                    site=site_name,
                    since_ts=batch_started_ts,
                    log=self.log,
                )
            except Exception:
                pass
        return success_count

    def execute_batch(self, adapter_cls: Type[BaseSiteAdapter], count: int = 1) -> int:
        """Resume-or-start a persistent, single-thread batch.

        Each successful account advances ``success_count``.  Failed attempts
        consume a bounded retry budget and rotate to the next proxy.  A run of
        consecutive failures opens the batch circuit; re-running the same
        command after cooldown resumes from the saved success count.
        """
        from core.batch_scheduler import (
            NoProxyCandidate,
            ProxyRotator,
            batch_options,
            load_batch_state,
            new_batch_state,
            save_batch_state,
            state_path,
        )

        site_name = _resolve_adapter_site_name(adapter_cls)
        requested = max(1, int(count or 1))
        opts = batch_options(self.config)
        path = state_path(self.output_dir, site_name)
        try:
            state = load_batch_state(path)
        except Exception as exc:
            self.log("error", f"批量状态文件损坏或无法读取，已拒绝覆盖：{exc}")
            return 0

        if state is not None and state.get("status") != "completed":
            if state.get("status") == "circuit_open":
                until = float(state.get("circuit_until") or 0.0)
                remain = int(until - time.time())
                if remain > 0:
                    self.log("warn", f"批量熔断冷却中：{site_name} 剩余 {max(1, remain)} 秒；本次不启动")
                    return 0
            state["target_count"] = max(int(state.get("target_count") or 0), requested)
            state["success_count"] = min(
                int(state.get("success_count") or 0), int(state["target_count"])
            )
            state["attempts_total"] = int(state.get("attempts_total") or 0)
            state["failed_attempts"] = int(state.get("failed_attempts") or 0)
            state["consecutive_failures"] = 0
            state["status"] = "running"
            state["circuit_until"] = 0.0
            self.log(
                "info",
                f"恢复批量任务：{site_name} 已完成 {state['success_count']}/{state['target_count']}，"
                f"继续剩余 {state['target_count'] - state['success_count']} 个",
            )
        else:
            state = new_batch_state(site_name, requested)
            self.log("info", f"开始批量任务：{site_name} 目标 {requested} 个（单线程串行）")

        goal = int(state["target_count"])
        save_batch_state(path, state)
        started = time.strftime("%Y-%m-%dT%H:%M:%S")
        rotator = (
            ProxyRotator(self.output_dir, self.config)
            if self.proxy_mode == "builtin" and not self.cdp_endpoint
            else None
        )
        needed = max(0, goal - int(state["success_count"]))
        attempt_budget = max(1, needed) * (1 + int(opts["retry_limit"]))
        attempts_this_run = 0
        gained = 0

        try:
            while int(state["success_count"]) < goal:
                if int(state["consecutive_failures"]) >= int(opts["max_consecutive_failures"]):
                    state["status"] = "circuit_open"
                    state["circuit_until"] = time.time() + float(opts["circuit_cooldown_s"])
                    self.log(
                        "warn",
                        f"批量熔断：{site_name} 连续失败 {state['consecutive_failures']} 次，"
                        f"冷却 {opts['circuit_cooldown_s']} 秒后重跑可继续",
                    )
                    break
                if attempts_this_run >= attempt_budget:
                    state["status"] = "paused"
                    self.log("warn", f"批量预算耗尽：{site_name} 本轮尝试 {attempts_this_run} 次，重跑可继续")
                    break

                proxy_info = None
                if rotator is not None:
                    try:
                        proxy_info = rotator.acquire()
                    except NoProxyCandidate as exc:
                        state["status"] = "proxy_wait"
                        state["last_error"] = str(exc)[:240]
                        self.log("warn", f"批量暂停（代理）：{exc}")
                        break

                self._forced_proxy = proxy_info
                self._batch_child = True
                try:
                    got = self.execute_adapter(adapter_cls, count=1, record_summary=False)
                    reason = str(getattr(self, "last_task_reason", "") or "")
                except Exception as exc:
                    got = 0
                    reason = f"{type(exc).__name__}: {exc}"[:120]
                finally:
                    self._batch_child = False
                    self._forced_proxy = None

                attempts_this_run += 1
                state["attempts_total"] = int(state.get("attempts_total") or 0) + 1
                if got:
                    gained += 1
                    state["success_count"] = int(state.get("success_count") or 0) + 1
                    state["consecutive_failures"] = 0
                    state["last_error"] = ""
                    if rotator is not None and proxy_info is not None:
                        rotator.report(proxy_info["id"], ok=True)
                    self.log(
                        "info",
                        f"批量进度：{state['success_count']}/{goal}（本次运行 +{gained}）",
                    )
                else:
                    state["failed_attempts"] = int(state.get("failed_attempts") or 0) + 1
                    state["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
                    state["last_error"] = (reason or "attempt failed")[:240]
                    if rotator is not None and proxy_info is not None:
                        rotator.report(proxy_info["id"], ok=False, error=state["last_error"])
                    self.log(
                        "warn",
                        f"批量进度：{state['success_count']}/{goal}，"
                        f"连续失败 {state['consecutive_failures']} 次，已切换资源",
                    )

                if int(state["success_count"]) >= goal:
                    state["status"] = "completed"
                    state["circuit_until"] = 0.0
                    save_batch_state(path, state)
                    self.log("success", f"批量完成：{site_name} {state['success_count']}/{goal}")
                    break
                if int(state["consecutive_failures"]) >= int(opts["max_consecutive_failures"]):
                    state["status"] = "circuit_open"
                    state["circuit_until"] = time.time() + float(opts["circuit_cooldown_s"])
                    save_batch_state(path, state)
                    self.log(
                        "warn",
                        f"批量熔断：{site_name} 连续失败 {state['consecutive_failures']} 次，"
                        f"冷却 {opts['circuit_cooldown_s']} 秒后重跑可继续",
                    )
                    break

                save_batch_state(path, state)
                if attempts_this_run < attempt_budget:
                    try:
                        delay_s = max(
                            0.0,
                            min(120.0, float((self.config.get("defaults") or {}).get("delay_between_s") or 0.0)),
                        )
                    except (TypeError, ValueError):
                        delay_s = 0.0
                    if delay_s > 0:
                        self.log("info", f"批量间隔：等待 {delay_s:.1f}s 后继续下一个账号")
                        time.sleep(delay_s)
        finally:
            save_batch_state(path, state)

        if state.get("status") != "completed":
            self.log(
                "info",
                f"批量未完成：{site_name} {state.get('success_count', 0)}/{goal}，"
                f"状态={state.get('status')}；修复资源后重跑同一命令会从断点继续",
            )
        try:
            from core.run_summary import record as _record_summary

            _record_summary(
                getattr(self, "output_dir", "results"),
                site=site_name,
                since_ts=started,
                log=self.log,
            )
        except Exception:
            pass
        return gained
