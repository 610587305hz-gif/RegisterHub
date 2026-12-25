"""EchoPai (回声投研) email/password registration adapter."""

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.adapter import BaseSiteAdapter
from core.identity import generate_identity
from core.imap_mail import BuiltinPoolMailClient


class EchoPaiAdapter(BaseSiteAdapter):
    site_name = "echopai"
    HOME_URL = "https://app.echopai.com/terminal"
    REGISTER_ENDPOINT = "https://api.huishengpai.com/api/v1/user/register"
    ME_ENDPOINT = "https://api.huishengpai.com/api/v1/user/me"
    SEND_VERIFY_ENDPOINT = "https://api.huishengpai.com/api/v1/user/me/send-verification"
    VERIFY_EMAIL_ENDPOINT = "https://api.huishengpai.com/api/v1/user/me/verify-email"
    ENSURE_API_KEY_ENDPOINT = "https://api.huishengpai.com/api/v1/me/api-keys/ensure"

    def __init__(self, page, context, config=None):
        super().__init__(page, context, config)
        self.mail_client: Optional[BuiltinPoolMailClient] = None
        self._identity: Dict[str, Any] = {}

    def target_url(self) -> str:
        return self.HOME_URL

    def _email_used_for_site(self, email: str) -> bool:
        try:
            meta_path = Path(self.config.get("output_dir", "./results")) / "accounts_meta.json"
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            email_low = email.strip().lower()
            per_site = ((data.get("by_site") or {}).get(self.site_name) or {})
            if isinstance(per_site, dict) and email_low in per_site:
                return True
            entry = (data.get("by_email") or {}).get(email_low)
            return isinstance(entry, dict) and entry.get("site") == self.site_name
        except Exception:
            return False

    def prepare_identity(self) -> Dict[str, Any]:
        mail_cfg = self.config.get("mail") or {}
        provider = str(mail_cfg.get("provider") or "").strip().lower()
        if provider != "builtin":
            raise RuntimeError("echopai 目前只支持 mail.provider=builtin 邮箱池")
        db_path = Path(self.config.get("output_dir", "./results")) / "builtin_mail.db"
        self.mail_client = BuiltinPoolMailClient(
            db_path=db_path,
            owner=self.site_name,
            include_unknown=False,
        )
        seen: set[str] = set()
        email = ""
        for _ in range(30):
            candidate = self.mail_client.create_mailbox()
            if not candidate:
                break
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
            print("[echopai] 内置邮箱池没有未在 EchoPai 使用过的 valid 邮箱")
            raise RuntimeError("no unused valid mailbox for echopai")
        defaults = self.config.get("defaults") or {}
        identity = generate_identity(
            locale=str(defaults.get("country") or "US"),
            password_length=int(defaults.get("password_length", 14) or 14),
        )
        identity["email"] = email
        self._identity = identity
        print(f"[echopai] 已租用邮箱 {email[:2]}***@{email.split('@')[-1]}", flush=True)
        return identity

    def _visible_button(self, needle: str, *, exact: bool = False):
        try:
            buttons = self.page.get_by_role("button")
            for i in range(buttons.count()):
                btn = buttons.nth(i)
                try:
                    if not btn.is_visible():
                        continue
                    text = (btn.inner_text() or "").strip()
                    if (text == needle) if exact else (needle in text):
                        return btn
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def _wait_register_entry(self, timeout_s: float = 30.0):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            entry = self._visible_button("免费试用7天")
            if entry is not None:
                return entry
            signin = self._visible_button("登录", exact=True)
            if signin is not None:
                try:
                    signin.click(timeout=5000)
                except Exception:
                    pass
            self.page.wait_for_timeout(1000)
        return None

    def fill_form(self, identity: Dict[str, Any]) -> bool:
        entry = self._wait_register_entry(timeout_s=15)
        if entry is None:
            print("[echopai] 未找到“注册 免费试用7天”入口", flush=True)
            return False
        try:
            entry.click(timeout=10000)
        except Exception:
            print("[echopai] 无法点击注册入口", flush=True)
            return False
        try:
            self.page.get_by_placeholder("确认密码").first.wait_for(state="visible", timeout=15000)
        except Exception:
            print("[echopai] 注册表单未展开", flush=True)
            return False
        fields = (
            ("邮箱", str(identity.get("email") or "")),
            ("昵称（选填）", str(identity.get("username") or "")),
            ("密码（至少8位）", str(identity.get("password") or "")),
            ("确认密码", str(identity.get("password") or "")),
        )
        try:
            for placeholder, value in fields:
                field = self.page.get_by_placeholder(placeholder).first
                field.fill(value, timeout=15000)
            for placeholder, value in fields:
                if self.page.get_by_placeholder(placeholder).first.input_value(timeout=5000) != value:
                    print(f"[echopai] 字段回读不一致：{placeholder}", flush=True)
                    return False
        except Exception:
            print("[echopai] 填写注册表单失败", flush=True)
            return False
        print("[echopai] 注册表单已填好并回读一致", flush=True)
        return True

    @staticmethod
    def _jwt_payload(token: str) -> Dict[str, Any]:
        try:
            part = token.split(".")[1]
            part += "=" * (-len(part) % 4)
            data = json.loads(base64.urlsafe_b64decode(part).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _me_matches(me: Dict[str, Any], email: str, uid: str = "") -> bool:
        if str(me.get("email") or "").strip().lower() != email.strip().lower():
            return False
        if uid and str(me.get("user_id") or "").strip() != uid:
            return False
        return bool(me.get("user_id"))

    @staticmethod
    def _verification_code_from_message(message: Dict[str, Any]) -> str:
        subject = str(message.get("subject") or "")
        if "echopai" not in subject.lower() and "验证码" not in subject:
            return ""
        blob = "\n".join([subject, str(message.get("text") or "")])
        match = re.search(r"(?<!\d)(\d{6})(?!\d)", blob)
        return match.group(1) if match else ""

    def _api_call(self, url: str, token: str, *, method: str = "GET",
                  payload: Optional[Dict[str, Any]] = None):
        """Call the EchoPai API from the logged-in page so the browser proxy is reused."""
        try:
            result = self.page.evaluate(
                """async ({url, token, method, payload}) => {
                    const init = {method, headers: {Authorization: 'Bearer ' + token}};
                    if (payload !== null) {
                        init.headers['Content-Type'] = 'application/json';
                        init.body = JSON.stringify(payload);
                    }
                    const r = await fetch(url, init);
                    let body = null;
                    try { body = await r.json(); } catch (e) { body = null; }
                    return {status: r.status, body};
                }""",
                {"url": url, "token": token, "method": method, "payload": payload},
            )
            if isinstance(result, dict):
                return int(result.get("status") or 0), result.get("body")
        except Exception:
            pass
        return 0, None

    def _wait_email_code(self, email: str, since_ts: float, timeout_s: float = 120.0) -> str:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                messages = self.mail_client.store.list_messages(email, top=12)
            except Exception:
                messages = []
            for message in messages or []:
                if float(message.get("receivedAt") or 0) < since_ts - 5:
                    continue
                code = self._verification_code_from_message(message)
                if code:
                    return code
            self.page.wait_for_timeout(2000)
        return ""

    def _verify_and_ensure_key(self, token: str) -> Optional[Dict[str, Any]]:
        sent_at = time.time()
        status, sent = self._api_call(self.SEND_VERIFY_ENDPOINT, token, method="POST")
        if status != 200:
            print(f"[echopai] 发送邮箱验证码失败 HTTP {status}", flush=True)
            return None
        code = self._wait_email_code(self._identity["email"], sent_at)
        if not code:
            print("[echopai] 等待 EchoPai 邮箱验证码超时", flush=True)
            return None
        print("[echopai] 已收到 EchoPai 邮箱验证码", flush=True)
        status, verified = self._api_call(
            self.VERIFY_EMAIL_ENDPOINT, token, method="POST", payload={"code": code},
        )
        if status != 200:
            print(f"[echopai] 邮箱验证失败 HTTP {status}", flush=True)
            return None
        status, me = self._api_call(self.ME_ENDPOINT, token)
        if status != 200 or not isinstance(me, dict) or not me.get("email_verified"):
            print("[echopai] 邮箱验证后 /user/me 未回显 email_verified=true", flush=True)
            return None
        status, key = self._api_call(self.ENSURE_API_KEY_ENDPOINT, token, method="POST")
        if status != 200 or not isinstance(key, dict) or not key.get("secret"):
            print(f"[echopai] 创建 API key 失败 HTTP {status}", flush=True)
            return None
        print(
            f"[echopai] 邮箱已验证，API key 已生成（…{key.get('secret_last4', '')}）",
            flush=True,
        )
        return key

    def submit_and_confirm(self) -> bool:
        submit = self._visible_button("注册", exact=True)
        if submit is None:
            print("[echopai] 未找到注册提交按钮", flush=True)
            return False
        try:
            with self.page.expect_response(
                lambda r: r.url.split("?", 1)[0] == self.REGISTER_ENDPOINT
                and r.request.method == "POST",
                timeout=30000,
            ) as response_info:
                submit.click(timeout=10000)
            response = response_info.value
        except Exception as exc:
            print(f"[echopai] 等待注册响应超时（{type(exc).__name__}）", flush=True)
            return False
        if response.status < 200 or response.status >= 300:
            try:
                detail = response.text()[:300].replace("\n", " ")
            except Exception:
                detail = ""
            print(f"[echopai] 注册失败 HTTP {response.status} {detail}", flush=True)
            return False
        try:
            payload = response.json()
        except Exception:
            print("[echopai] 注册响应不是 JSON", flush=True)
            return False
        token = str(payload.get("token") or "").strip()
        if not token:
            print("[echopai] 注册响应缺少 token", flush=True)
            return False

        uid = str(self._jwt_payload(token).get("sub") or "").strip()
        me: Dict[str, Any] = {}
        try:
            result = self.page.evaluate(
                """async ({url, token}) => {
                    const r = await fetch(url, {headers: {Authorization: 'Bearer ' + token}});
                    let data = null;
                    try { data = await r.json(); } catch (e) {}
                    return {status: r.status, data};
                }""",
                {"url": self.ME_ENDPOINT, "token": token},
            )
            if isinstance(result, dict) and result.get("status") == 200:
                me = result.get("data") or {}
        except Exception:
            me = {}
        if not isinstance(me, dict) or not self._me_matches(me, self._identity["email"], uid):
            print("[echopai] 注册后 /user/me 未回显同一邮箱，拒绝记为成功", flush=True)
            return False

        key: Optional[Dict[str, Any]] = None
        if not me.get("email_verified"):
            key = self._verify_and_ensure_key(token)
            if key is None:
                return False
            status, refreshed = self._api_call(self.ME_ENDPOINT, token)
            if status == 200 and isinstance(refreshed, dict):
                me = refreshed
        else:
            status, key = self._api_call(self.ENSURE_API_KEY_ENDPOINT, token, method="POST")
            if status != 200 or not isinstance(key, dict) or not key.get("secret"):
                print(f"[echopai] 获取 API key 失败 HTTP {status}", flush=True)
                return False

        display_name = str(me.get("display_name") or self._identity.get("username") or "").strip()
        self.account_data = {
            "email": self._identity["email"],
            "password": self._identity["password"],
            "username": display_name,
            "api_key": str(key.get("secret") or ""),
            "api_key_id": str(key.get("key_id") or ""),
            "api_key_last4": str(key.get("secret_last4") or ""),
            "api_key_status": str(key.get("status") or ""),
            "api_key_created_at": str(key.get("created_at") or ""),
            "session_token": token,
            "user_id": str(me.get("user_id") or uid),
            "email_verified": bool(me.get("email_verified")),
            "tier": str(me.get("tier") or ""),
            "trial_expires_at": str(me.get("trial_expires_at") or ""),
            "trial_days_left": me.get("trial_days_left"),
            "profile_url": self.page.url,
        }
        print(
            f"[echopai] 注册成功：{display_name}（email_verified=true，"
            f"API key …{self.account_data.get('api_key_last4', '')}，"
            f"tier={me.get('tier')}，trial_days_left={me.get('trial_days_left')}）",
            flush=True,
        )
        return True

    def run(self) -> bool:
        self.account_data = {}
        try:
            self.safe_navigate(self.target_url(), timeout=60000)
            if self._wait_register_entry(timeout_s=30) is None:
                print("[echopai] 首页未出现注册入口")
                return False
            identity = self.prepare_identity()
            if not self.fill_form(identity):
                return False
            return self.submit_and_confirm()
        except Exception as exc:
            print(f"[echopai] 流程中止（{type(exc).__name__}）")
            return False
