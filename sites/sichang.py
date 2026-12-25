"""思畅 AI 单账号注册。本人在浏览器中确认声明并完成原生验证。"""

from __future__ import annotations

import html
import json
import os
import re
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlsplit

from core.adapter import BaseSiteAdapter
from core.identity import generate_identity
from core.imap_mail import BuiltinPoolMailClient, SingleImapMailClient
from core.locks import atomic_write_text_safe
from core.mail_client import DisposableMailClient
from core.secrets import protect_secret, sanitize_error_text, unprotect_secret
from core.stages import stage_timer


class SichangAdapter(BaseSiteAdapter):
    site_name = "sichang"
    ORIGIN = "https://sichang.xyz"
    SIGNUP_URL = ORIGIN + "/register"
    LOGIN_URL = ORIGIN + "/login"
    WORKSPACE = re.compile(r"^https://sichang\.xyz/chat/?(?:[?#].*)?$")
    VERIFY_PATTERN = r"""https://sichang\.xyz/verify-email\?[^\s<>"']+"""

    def __init__(self, page, context, config=None):
        super().__init__(page, context, config)
        self.mail_client: Optional[Any] = None
        self._pending = Path(self.config.get("output_dir", "./results")) / "sichang.pending"
        self._resend_used = False
        self._verified = False
        self._email_sent = True
        self._is_resume = False
        self._manual_email = False
        self._auto_confirm = bool((self.config.get("defaults") or {}).get("auto_confirm", False))

    def target_url(self) -> str:
        return self.SIGNUP_URL

    def prepare_identity(self) -> Dict[str, Any]:
        defaults = self.config.get("defaults") or {}
        mail_cfg = self.config.get("mail") or {}
        browser_cfg = self.config.get("browser") or {}

        mail_provider = str(mail_cfg.get("provider") or "").strip().lower()
        use_disposable = defaults.get("use_disposable_mail", True)
        locale = defaults.get("country", "US")
        pwd_len = int(defaults.get("password_length", 14) or 14)
        proxy = str(browser_cfg.get("proxy") or "").strip() or None

        if mail_provider == "builtin":
            db_path = Path(self.config.get("output_dir", "./results")) / "builtin_mail.db"
            self.mail_client = BuiltinPoolMailClient(db_path=db_path, owner="sichang")
            seen: set[str] = set()
            email = ""
            for _ in range(20):
                candidate = self.mail_client.create_mailbox()
                if candidate in seen:
                    self.mail_client.release()
                    break
                seen.add(candidate)
                if self._email_used_for_site(candidate):
                    self.mail_client.release()
                    continue
                email = candidate
                break
            if not email:
                print("[sichang] 内置邮箱池没有未在思畅 AI 使用过的新邮箱，请先导入新的 Outlook/IMAP 邮箱。")
                raise RuntimeError("no unused mailbox for sichang")
            ident = generate_identity(locale=locale, password_length=pwd_len)
            ident["email"] = email
        elif mail_provider == "imap" or (not mail_provider and not use_disposable):
            ident = generate_identity(locale=locale, password_length=pwd_len)
            imap_server = str(mail_cfg.get("imap_server") or "").strip()
            imap_user = str(mail_cfg.get("imap_user") or "").strip()
            imap_password = str(mail_cfg.get("imap_password") or "")
            if imap_server and imap_user and imap_password:
                self.mail_client = SingleImapMailClient(
                    server=imap_server,
                    port=int(mail_cfg.get("imap_port") or 993),
                    user=imap_user,
                    password=imap_password,
                )
                ident["email"] = imap_user
            elif self.config.get("email"):
                # 用户提供的常用邮箱：本机无法读取其收件箱，注册后由用户点击验证链接。
                ident["email"] = str(self.config["email"]).strip()
                self.mail_client = None
                self._manual_email = True
            else:
                raise ValueError("邮箱验证需要可收信的邮箱，请检查 IMAP 配置")
        else:
            providers = mail_cfg.get("disposable_providers")
            if not (isinstance(providers, list) and providers):
                # mail.tm has been returning no domains and tempmail.io has not
                # delivered the site's verification mail, so prefer the
                # working Guerrilla Mail channel for this site.
                providers = ["guerrillamail", "tempmail.io", "mail.tm"]
            tempmail_domain = str(mail_cfg.get("tempmail_domain") or "").strip()
            if tempmail_domain:
                os.environ["REGISTERHUB_TEMPMAIL_DOMAIN"] = tempmail_domain
            mydisposable_domain = str(mail_cfg.get("mydisposable_domain") or "").strip()
            if mydisposable_domain:
                os.environ["REGISTERHUB_MYDISPOSABLE_DOMAIN"] = mydisposable_domain
            self.mail_client = DisposableMailClient(proxy=proxy, providers=providers)
            ident = generate_identity(
                locale=locale,
                mail_client=self.mail_client,
                password_length=pwd_len,
            )

        # 只有登录复核成功后才将口令交给 runner，避免失败记录包含口令。
        self._identity = ident
        provider = getattr(self.mail_client, "provider", None) or mail_provider
        print(f"[sichang] 邮箱已就绪，服务商={provider}")
        return ident

    def _email_used_for_site(self, email: str) -> bool:
        try:
            meta_path = Path(self.config.get("output_dir", "./results")) / "accounts_meta.json"
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            email_low = email.strip().lower()
            per_site = ((data.get("by_site") or {}).get(self.site_name) or {})
            if isinstance(per_site, dict) and email_low in per_site:
                return True
            # Backward compatibility: records written before by_site existed.
            entry = (data.get("by_email") or {}).get(email_low)
            return isinstance(entry, dict) and entry.get("site") == self.site_name
        except Exception:
            return False

    def _checkpoint(self):
        """已创建但尚未复核的单个账号，独立加密保存，不进入成功或失败台账。"""
        if isinstance(self.mail_client, BuiltinPoolMailClient):
            mail_state = {
                "address": str(self.mail_client.email or self._identity["email"]),
                "provider": "builtin",
                "credential": "",
            }
        elif isinstance(self.mail_client, DisposableMailClient):
            mail_state = self.mail_client.mailbox_session()
        elif self.mail_client is None:
            mail_state = None
        else:
            return
        state = {
            "site": self.site_name, "submitted_at": self._submitted_at, "email_sent": self._email_sent,
            "verified": self._verified, "resend_used": self._resend_used,
            "mail": mail_state,
            "identity": {k: self._identity[k] for k in ("email", "password", "username")},
        }
        atomic_write_text_safe(self._pending, protect_secret(json.dumps(state)))

    def _resume(self) -> bool:
        print("[sichang] 发现待验证记录，继续原账号，不提交注册")
        state = json.loads(unprotect_secret(self._pending.read_text(encoding="utf-8")))
        mail_state = state.get("mail")
        if (state.get("site") != self.site_name
                or (mail_state and mail_state.get("address") != state["identity"]["email"])):
            print("[sichang] 待验证记录与邮箱不匹配")
            return False
        self._identity = state["identity"]
        self._submitted_at = state["submitted_at"]
        self._verified = state["verified"]
        self._email_sent = state["email_sent"]
        self._resend_used = state["resend_used"]
        self._is_resume = True
        self._manual_email = not bool(mail_state)
        if mail_state:
            if mail_state.get("provider") == "builtin":
                self.mail_client = BuiltinPoolMailClient(
                    db_path=Path(self.config.get("output_dir", "./results")) / "builtin_mail.db",
                    owner="sichang",
                )
                self.mail_client.email = mail_state["address"]
                self.mail_client._leased_at = time.time()
            else:
                self.mail_client = DisposableMailClient(proxy=(self.config.get("browser") or {}).get("proxy"))
                self.mail_client.resume_mailbox(mail_state)
        else:
            self.mail_client = None
        return self._finish_registration()

    def run(self) -> bool:
        self.account_data = {}
        try:
            if self._pending.exists():
                return self._resume()
            self.safe_navigate(self.target_url())
            if self.page.url != self.SIGNUP_URL:
                print("[sichang] 注册页地址异常，停止提交")
                return False
            self.page.locator("form #email").wait_for(state="visible", timeout=30000)
            headless = os.getenv("RH_OVERRIDE_HEADLESS", "").strip().lower()
            if headless not in {"1", "true", "yes", "0", "false", "no"}:
                headless = str((self.config.get("browser") or {}).get("headless", False)).lower()
            if (headless in {"1", "true", "yes"}
                    and not (self.config.get("browser") or {}).get("cdp_endpoint")
                    and not self._auto_confirm):
                print("[sichang] 注册页已打开，本人确认和人机验证需要可见窗口。"
                      "请使用 RH_OVERRIDE_HEADLESS=false，本次未申请邮箱或提交注册。")
                return False
            return self.fill_form(self.prepare_identity()) and self.submit_and_confirm()
        except Exception as exc:
            # 页面导航异常可能包含验证链接，禁止将其写入失败日志。
            print(f"[sichang] 流程中止（{type(exc).__name__}）")
            return False

    def _fill_credentials(self, email: str, password: str, *, signup: bool) -> bool:
        expected_url = self.SIGNUP_URL if signup else self.LOGIN_URL
        if self.page.url != expected_url:
            return False
        fields = {"email": email, "password": password}
        if signup:
            fields["confirm"] = password
        for key, value in fields.items():
            self.page.locator(f"form #{key}").fill(value, timeout=15000)
        return self.page.url == expected_url and all(
            self.page.locator(f"form #{key}").input_value(timeout=5000) == value
            for key, value in fields.items()
        )

    def fill_form(self, identity: Dict[str, Any]) -> bool:
        if not self._fill_credentials(identity["email"], identity["password"], signup=True):
            print("[sichang] 注册字段回读不一致")
            return False
        if self.page.locator('form input[type="checkbox"]').count() != 2:
            print("[sichang] 年龄或条款确认项与预期不符")
            return False
        if self._auto_confirm:
            boxes = self.page.locator('form input[type="checkbox"]')
            for index in range(2):
                box = boxes.nth(index)
                if not box.is_checked():
                    box.check(force=True, timeout=5000)
                if not box.is_checked():
                    print(f"[sichang] 年龄/条款确认项 {index + 1} 未能勾选")
                    return False
            print("[sichang] 注册字段回读一致，已自动确认年龄与条款，等待 Turnstile。", flush=True)
        else:
            print("[sichang] 注册字段回读一致，请本人确认年龄、条款并完成人机验证，随后将自动提交一次。", flush=True)
        return True

    def _wait_for_turnstile(self, timeout_s: Optional[float] = None) -> bool:
        """仅等待页面确认就绪。用户与站点原生组件交互，票据由站点表单管理。"""
        if timeout_s is None:
            timeout_s = 240.0 if self._auto_confirm else 600.0
        if self._auto_confirm:
            return self._wait_for_turnstile_auto(timeout_s)
        try:
            self.page.wait_for_function(
                """() => {
                    const boxes = [...document.querySelectorAll('form input[type=checkbox]')];
                    const response = document.querySelector('input[name="cf-turnstile-response"]');
                    const submit = document.querySelector('form button[type=submit]');
                    return boxes.length === 2 && boxes.every(box => box.checked)
                        && !!response?.value.trim() && !!submit && !submit.disabled;
                }""",
                timeout=int(timeout_s * 1000),
                polling=300,
            )
            return self.page.url == self.SIGNUP_URL
        except Exception as exc:
            print(f"[sichang] 未完成本人确认或人机验证（{type(exc).__name__}），未提交")
            return False

    def _read_turnstile_token(self) -> str:
        try:
            value = self.page.evaluate(
                """() => {
                    try {
                        const v = window.turnstile && window.turnstile.getResponse
                            ? window.turnstile.getResponse() : '';
                        if (v) return v;
                    } catch (e) {}
                    const el = document.querySelector('input[name="cf-turnstile-response"]');
                    return el ? (el.value || '') : '';
                }"""
            )
            return str(value or "").strip()
        except Exception:
            return ""

    def _visible_turnstile_frame(self):
        """Return the challenge frame only when its real checkbox is painted."""
        for frame in self.page.frames:
            if "challenges.cloudflare.com" not in (frame.url or ""):
                continue
            try:
                frame_el = frame.frame_element()
                frame_el.scroll_into_view_if_needed(timeout=2000)
                box = frame_el.bounding_box()
                if not box or box["width"] < 100 or box["height"] < 30:
                    continue
                image = self.page.screenshot(clip=box, timeout=5000)
                from PIL import Image
                histogram = Image.open(BytesIO(image)).convert("L").histogram()
                total = sum(histogram)
                dark_ratio = sum(histogram[:160]) / total if total else 0.0
                if dark_ratio >= 0.004:
                    return frame
            except Exception:
                continue
        return None

    def _wait_for_turnstile_auto(self, timeout_s: float) -> bool:
        """Wait for the painted Turnstile checkbox, click it, and wait for a token."""
        start = time.monotonic()
        deadline = start + timeout_s
        clicks = 0
        last_click = 0.0
        next_status = 0.0
        print("[sichang] 自动流程：等待 Turnstile 复选框真正渲染…", flush=True)
        while time.monotonic() < deadline:
            token = self._read_turnstile_token()
            if len(token) > 20:
                print(f"[sichang] Turnstile 已通过（token 长度 {len(token)}）", flush=True)
                return True

            now = time.monotonic()
            # 加载时的 iframe 虽然已有 checkbox DOM，但画面尚未绘制；过早点击会让
            # 挑战反复重启。这里以截图像素为准，只点已经真正画出来的复选框。
            if now - last_click >= 25 and clicks < 3:
                frame = self._visible_turnstile_frame()
                if frame is not None:
                    try:
                        checkbox = frame.locator('input[type="checkbox"]').first
                        if checkbox.count() > 0:
                            checkbox.click(timeout=5000)
                            clicks += 1
                            last_click = time.monotonic()
                            print(f"[sichang] 已点击 Turnstile 复选框（第 {clicks} 次）", flush=True)
                    except Exception as exc:
                        print(f"[sichang] Turnstile 点击异常（{type(exc).__name__}）", flush=True)

            if now >= next_status:
                print(f"[sichang] 等待人机验证中（已等 {int(now - start)}s）", flush=True)
                next_status = now + 15
            self.page.wait_for_timeout(500)

        print(f"[sichang] 自动人机验证未通过（等待 {int(timeout_s)}s，点击 {clicks} 次）", flush=True)
        return False

    @classmethod
    def _verification_link(cls, text: str) -> Optional[str]:
        cleaned = html.unescape(text or "").replace("\\u0026", "&").replace("\\/", "/")
        for raw in re.findall(r"""https?://[^\s<>"']+""", cleaned):
            link = raw.rstrip(".,;)")
            if not re.fullmatch(cls.VERIFY_PATTERN, link):
                continue
            parsed = urlsplit(link)
            tokens = parse_qs(parsed.query, keep_blank_values=True).get("token", [])
            if len(tokens) == 1 and tokens[0].strip():
                return link
        return None

    def _wait_for_verification_link(self, timeout_s: int = 150) -> Optional[str]:
        print("[sichang] 等待验证邮件")
        if isinstance(self.mail_client, (SingleImapMailClient, BuiltinPoolMailClient)):
            # 两个客户端均支持以正则提取完整匹配内容。
            link = self.mail_client.poll_for_verification_code(
                pattern=self.VERIFY_PATTERN, timeout_secs=timeout_s, since_ts=self._submitted_at,
            )
            return self._verification_link(link or "")

        deadline = time.monotonic() + timeout_s
        seen = set()
        polls = read_errors = max_messages = 0
        last_error = None
        while time.monotonic() < deadline:
            messages = self.mail_client.check_messages()
            polls += 1
            max_messages = max(max_messages, len(messages))
            if self.mail_client.last_read_error:
                read_errors += 1
                last_error = self.mail_client.last_read_error
            for message in messages:
                mid = message.get("id")
                if mid in seen:
                    continue
                link = self._verification_link(message.get("body") or "")
                if link:
                    return link
                if mid is None:
                    continue
                body = self.mail_client.read_message(mid)
                if self.mail_client.last_read_error:
                    read_errors += 1
                    last_error = self.mail_client.last_read_error
                if body:
                    seen.add(mid)
                    link = self._verification_link(body)
                    if link:
                        return link
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(3, remaining))
        print(f"[sichang] 收件轮询 {polls} 次，最多 {max_messages} 封，"
              f"读取异常 {read_errors} 次，最近错误={last_error or '无'}")
        return None

    @staticmethod
    def _success_json(response) -> Optional[dict]:
        if not 200 <= response.status < 300:
            return None
        try:
            data = response.json()
        except Exception:
            return None
        if (not isinstance(data, dict) or data.get("error")
                or data.get("success") is False or data.get("ok") is False):
            return None
        return data

    def _report_rejection(self, response):
        try:
            body = response.json()
        except Exception:
            body = None
        reason = (body.get("error") or body.get("message")) if isinstance(body, dict) else None
        if isinstance(reason, str):
            for key in ("password", "email"):
                reason = reason.replace(self._identity[key], "***")
            reason = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+|[A-Za-z0-9_.-]{24,}", "***", reason)
            print(f"[sichang] 注册被拒：{sanitize_error_text(reason, 150)}")
        else:
            print("[sichang] 注册响应没有可识别的错误说明")

    def _expect_post(self, path: str):
        return self.page.expect_response(
            lambda r: r.request.method == "POST" and r.url == self.ORIGIN + path,
            timeout=45000,
        )

    def _resend_verification(self, email: str) -> bool:
        response = self.context.request.post(
            self.ORIGIN + "/api/auth/verify-email/resend",
            data={"email": email}, timeout=20000, max_redirects=0,
        )
        print(f"[sichang] 重发验证邮件 HTTP {response.status}")
        return self._success_json(response) is not None

    def _verify_email(self, link: str) -> bool:
        if not link or self._verification_link(link) != link:
            return False
        with self._expect_post("/api/auth/verify-email/confirm") as result:
            self.page.goto(link, wait_until="domcontentloaded", timeout=60000)
        response = result.value
        print(f"[sichang] 邮箱验证 HTTP {response.status}")
        if self._success_json(response) is None:
            return False
        # 失败页也会显示登录入口，文案为“去登录并重发验证邮件”。
        self.page.locator('a[href="/login"]').get_by_text("去登录", exact=True).wait_for(
            state="visible", timeout=20000,
        )
        return True

    def _login_and_confirm_session(self, email: str, password: str) -> bool:
        print("[sichang] 正在登录并复核会话")
        self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        if not self._fill_credentials(email, password, signup=False):
            return False
        self.page.locator('form button[type="submit"]').click(timeout=10000)
        self.page.wait_for_url(self.WORKSPACE, wait_until="domcontentloaded", timeout=45000)
        response = self.context.request.get(
            self.ORIGIN + "/api/auth/session", headers={"Cache-Control": "no-store"},
            timeout=20000, max_redirects=0,
        )
        session = self._success_json(response) or {}
        user = session.get("user")
        actual = user.get("email") if isinstance(user, dict) else None
        match = isinstance(actual, str) and bool(actual.strip()) and actual.strip().lower() == email.strip().lower()
        print(f"[sichang] 会话 HTTP {response.status}，邮箱匹配={match}")
        return match and bool(self.WORKSPACE.fullmatch(self.page.url))

    def submit_registration(self) -> bool:
        """提交一次注册，允许人工操作结束后在无头模式继续验证。"""
        if self._pending.exists():
            print("[sichang] 已存在待验证记录，拒绝重复提交")
            return False
        if not self._wait_for_turnstile():
            return False
        email, password = self._identity["email"], self._identity["password"]
        for key, expected in (("email", email), ("password", password), ("confirm", password)):
            if self.page.locator(f"form #{key}").input_value() != expected:
                print("[sichang] 等待期间注册信息发生变化，停止提交")
                return False
        self._submitted_at = time.time()
        with self._expect_post("/api/auth/register") as result:
            self.page.locator('form button[type="submit"]').click(timeout=10000)
        response = result.value
        payload = self._success_json(response)
        print(f"[sichang] 注册 HTTP {response.status}")
        if payload is None or not isinstance(payload.get("emailSent"), bool):
            self._report_rejection(response)
            print("[sichang] 未确认注册结果，停止自动提交")
            return False
        self._email_sent = payload["emailSent"]
        self._checkpoint()
        return True

    def submit_and_confirm(self) -> bool:
        return self.submit_registration() and self._finish_registration()

    def _finish_registration(self) -> bool:
        email, password = self._identity["email"], self._identity["password"]
        if self._manual_email:
            if not self._is_resume:
                self._checkpoint()
                print(f"[sichang] 验证邮件已发送到 {email}。请打开邮箱点击验证链接，"
                      "完成后重新运行 main.py --run sichang 继续登录确认。")
                return False
            if not self._login_and_confirm_session(email, password):
                print("[sichang] 登录尚未成功：请确认邮箱验证链接已点击，然后重新运行续跑。")
                return False
            self._verified = True
            self.account_data = self._identity
            self._pending.unlink(missing_ok=True)
            print("[sichang] 已进入 /chat，邮箱和登录会话复核通过")
            return True
        if not self._verified:
            with stage_timer("wait_mail"):
                link = self._wait_for_verification_link() if self._email_sent else None
                if not link and not self._resend_used:
                    self._resend_used = True
                    self._checkpoint()
                    if self._resend_verification(email):
                        self._email_sent = True
                        self._checkpoint()
                        link = self._wait_for_verification_link()
            if not link:
                print("[sichang] 未收到有效的验证链接")
                return False
            if not self._verify_email(link):
                return False
            self._verified = True
            self._checkpoint()
        if not self._login_and_confirm_session(email, password):
            return False
        self.account_data = self._identity
        self._pending.unlink(missing_ok=True)
        print("[sichang] 已进入 /chat，邮箱和登录会话复核通过")
        return True
