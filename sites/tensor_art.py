"""Tensor.art email magic-link registration adapter."""

from __future__ import annotations

import base64
import html
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urljoin, urlsplit

from core.adapter import BaseSiteAdapter
from core.imap_mail import BuiltinPoolMailClient


class TensorArtAdapter(BaseSiteAdapter):
    site_name = "tensor_art"
    HOME_URL = "https://tensor.art/"
    PROFILE_RE = re.compile(r"^https://tensor\.art/u/(\d+)(?:[/?#].*)?$")
    SIGN_IN_NAMES = ("Sign In", "登录", "登入")
    CONTINUE_NAMES = ("Continue", "继续")
    EMAIL_PLACEHOLDERS = ("Email Address", "邮箱地址", "電子郵件地址")

    def __init__(self, page, context, config=None):
        super().__init__(page, context, config)
        self.mail_client: Optional[BuiltinPoolMailClient] = None
        self._identity: Dict[str, Any] = {}
        self._email_sent_at = 0.0
        self._turnstile_clicks = 0
        self._last_turnstile_click = 0.0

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
            raise RuntimeError("tensor_art 目前只支持 mail.provider=builtin 邮箱池")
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
            print("[tensor_art] 内置邮箱池没有未在 Tensor.art 使用过的 valid 邮箱")
            raise RuntimeError("no unused valid mailbox for tensor_art")
        self._identity = {"email": email}
        print(f"[tensor_art] 已租用邮箱 {email[:2]}***@{email.split('@')[-1]}", flush=True)
        return self._identity

    def _wait_home_ready(self, timeout_s: float = 90.0) -> bool:
        """Wait for the Cloudflare interstitial to resolve into the real home page."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self._visible_button(self.SIGN_IN_NAMES) is not None:
                    return True
            except Exception:
                pass
            try:
                title = (self.page.title() or "").lower()
                if "just a moment" in title or "attention required" in title:
                    self.page.wait_for_timeout(1000)
                    continue
            except Exception:
                pass
            self.page.wait_for_timeout(1000)
        return False

    def _visible_button(self, names):
        """The site's buttons sometimes expose an accessible-name mismatch under patchright.

        Try exact accessible names first, then raw button text. Never return a hidden button.
        """
        for name in names:
            loc = self.page.get_by_role("button", name=name, exact=True)
            try:
                for i in range(loc.count()):
                    if loc.nth(i).is_visible():
                        return loc.nth(i)
            except Exception:
                pass
        for name in names:
            loc = self.page.locator("button").filter(has_text=name)
            try:
                for i in range(loc.count()):
                    if loc.nth(i).is_visible():
                        return loc.nth(i)
            except Exception:
                pass
        return None

    def fill_form(self, identity: Dict[str, Any]) -> bool:
        email = str(identity.get("email") or "").strip()
        if not email:
            return False
        field = None
        for attempt in range(2):
            sign = self.page.get_by_role("button", name="登录", exact=True).first
            if not (sign.count() and sign.is_visible()):
                sign = self._visible_button(self.SIGN_IN_NAMES)
            if sign is None:
                print("[tensor_art] 未找到登录按钮", flush=True)
                return False
            sign.click(timeout=10000)
            try:
                for ph in self.EMAIL_PLACEHOLDERS:
                    loc = self.page.get_by_placeholder(ph).first
                    if loc.count() and loc.is_visible():
                        field = loc
                        break
                if field is not None:
                    break
                self.page.wait_for_timeout(1000)
            except Exception:
                self.page.wait_for_timeout(1000)
        if field is None:
            print("[tensor_art] 点击登录后未出现邮箱输入框", flush=True)
            return False
        field.fill(email)
        print("[tensor_art] 已填写登录邮箱", flush=True)
        cont = self._visible_button(self.CONTINUE_NAMES)
        if cont is None:
            print("[tensor_art] 邮箱弹窗中未找到继续按钮", flush=True)
            return False
        self._email_sent_at = time.time()
        cont.click(timeout=10000)
        print("[tensor_art] 已点击继续，等待 Cloudflare 与登录邮件", flush=True)
        return True

    @staticmethod
    def extract_magic_link(html_text: str, text_text: str = "") -> Optional[str]:
        """Extract the click tracking link from the Tensor.Art sign-in mail."""
        blob = html.unescape((html_text or "") + "\n" + (text_text or ""))
        blob = blob.replace("\\u0026", "&").replace("\\/", "/")
        candidates: list[str] = []
        for raw in re.findall(r'href\s*=\s*["\']([^"\']+)["\']', blob, flags=re.I):
            link = html.unescape(raw).strip().rstrip(".,;)")
            if link.startswith("/"):
                link = urljoin("https://tensor.art/", link)
            low = link.lower()
            if "tensor.art" in urlsplit(link).netloc.lower() and (
                "/track/click2/" in low or "/signin/auth/callback" in low
            ):
                candidates.append(link)
        if not candidates:
            for raw in re.findall(r"""https?://[^\s<>"']+""", blob):
                link = raw.strip().rstrip(".,;)")
                low = link.lower()
                if "tensor.art" in urlsplit(link).netloc.lower() and (
                    "/track/click2/" in low or "/signin/auth/callback" in low
                ):
                    candidates.append(link)
        # Prefer a direct callback over a tracking redirect.
        for link in candidates:
            if "/signin/auth/callback" in link.lower():
                return link
        return candidates[0] if candidates else None

    def _read_magic_link(self) -> Optional[str]:
        if not self.mail_client or not self.mail_client.email:
            return None
        try:
            msgs = self.mail_client.store.list_messages(self.mail_client.email, top=12)
        except Exception:
            return None
        for msg in msgs or []:
            subject = str(msg.get("subject") or "").lower()
            if "tensor" not in subject and "sign in" not in subject:
                continue
            link = self.extract_magic_link(str(msg.get("html") or ""), str(msg.get("text") or ""))
            if link:
                return link
        return None

    def _click_turnstile_if_painted(self) -> None:
        """Click an actually painted Cloudflare checkbox; do nothing if auto-challenge."""
        now = time.monotonic()
        if self._turnstile_clicks >= 3 or now - self._last_turnstile_click < 25:
            return
        try:
            from PIL import Image
            from io import BytesIO

            for frame in self.page.frames:
                if "challenges.cloudflare.com" not in (frame.url or ""):
                    continue
                frame_el = frame.frame_element()
                box = frame_el.bounding_box()
                if not box or box["width"] < 100 or box["height"] < 30:
                    continue
                image = self.page.screenshot(clip=box, timeout=5000)
                hist = Image.open(BytesIO(image)).convert("L").histogram()
                if sum(hist[:160]) / max(1, sum(hist)) < 0.004:
                    continue
                cb = frame.locator('input[type="checkbox"]').first
                if cb.count():
                    cb.click(timeout=5000)
                    self._turnstile_clicks += 1
                    self._last_turnstile_click = time.monotonic()
                    print(f"[tensor_art] 已点击 Cloudflare 复选框（{self._turnstile_clicks}）", flush=True)
                    return
        except Exception:
            return

    def _wait_for_magic_link(self, timeout_s: float = 180.0) -> Optional[str]:
        deadline = time.monotonic() + timeout_s
        next_log = 0.0
        while time.monotonic() < deadline:
            link = self._read_magic_link()
            if link:
                print("[tensor_art] 已收到 Sign in to Tensor.Art 登录链接", flush=True)
                return link
            self._click_turnstile_if_painted()
            now = time.monotonic()
            if now >= next_log:
                print(f"[tensor_art] 等待登录邮件中（跳过 Turnstile 点击 {self._turnstile_clicks} 次）", flush=True)
                next_log = now + 20
            self.page.wait_for_timeout(1500)
        return None

    @staticmethod
    def _jwt_payload(token: str) -> Dict[str, Any]:
        try:
            part = token.split(".")[1]
            part += "=" * (-len(part) % 4)
            data = json.loads(base64.urlsafe_b64decode(part).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def submit_and_confirm(self) -> bool:
        link = self._wait_for_magic_link()
        if not link:
            print("[tensor_art] 未收到登录邮件链接")
            return False
        self.page.goto(link, wait_until="domcontentloaded", timeout=90000)
        deadline = time.monotonic() + 45
        token = ""
        while time.monotonic() < deadline:
            for cookie in self.context.cookies():
                if cookie.get("name") == "ta_token_prod" and cookie.get("value"):
                    token = str(cookie["value"])
                    break
            if token:
                break
            self.page.wait_for_timeout(1000)
        if not token:
            print(f"[tensor_art] 登录回调后没有发现 ta_token_prod cookie（url={self.page.url[:120]}）")
            return False

        self.page.wait_for_timeout(1500)
        payload = self._jwt_payload(token)
        uid = ""
        for key in ("userId", "user_id", "uid"):
            if payload.get(key):
                uid = str(payload[key]).strip()
                break
        if not uid:
            m = self.PROFILE_RE.match(self.page.url)
            if m:
                uid = m.group(1)
        if not uid:
            try:
                values = self.page.locator("input").evaluate_all(
                    "els => els.map(e => e.value || '')"
                )
                m = re.search(r"user_(\d+)", " ".join(str(v) for v in values))
                if m:
                    uid = m.group(1)
            except Exception:
                pass
        if not uid:
            print(f"[tensor_art] 已拿到会话 cookie，但无法解析 userId（url={self.page.url[:120]}）")
            return False
        username = f"user_{uid}"
        try:
            body = self.page.locator("body").inner_text(timeout=5000)
        except Exception:
            body = ""
        try:
            values = self.page.locator("input").evaluate_all(
                "els => els.map(e => e.value || '')"
            )
            text_proof = "\n".join([body, str(self.page.title() or "")] + [str(v) for v in values])
        except Exception:
            text_proof = body
        if username not in text_proof and str(payload.get("userId") or "") != uid:
            print("[tensor_art] 用户页缺少账号身份回显，拒绝记为成功")
            return False
        self.account_data = {
            "email": self._identity["email"],
            "password": "",
            "username": username,
            "api_key": token,
            "user_id": uid,
            "profile_url": self.page.url,
        }
        print(f"[tensor_art] 注册成功：{username}（{self.page.url[:70]}）", flush=True)
        return True

    def run(self) -> bool:
        self.account_data = {}
        try:
            self.safe_navigate(self.target_url(), timeout=60000)
            if not self._wait_home_ready():
                print("[tensor_art] 首页未通过 Cloudflare 或未找到登录按钮")
                return False
            self.fill_form(self.prepare_identity())
            return self.submit_and_confirm()
        except Exception as exc:
            print(f"[tensor_art] 流程中止（{type(exc).__name__}）")
            return False
