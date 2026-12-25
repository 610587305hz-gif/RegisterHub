"""
Disposable Email Client -- Multi-Backend with Automatic Failover.

Provides zero-configuration temporary mailboxes for account registration
workflows that require email verification.

Design notes
------------
* Three independent public providers are supported. If one is down, rate
  limited, or returns an unexpected payload, the client transparently fails
  over to the next. A single dead provider must never break a registration run.
* Every failure is surfaced as an exception. The client NEVER fabricates a
  placeholder address on network failure -- writing a fake mailbox into a
  signup form produces a silent hang instead of an actionable error.
* No credentials required. These are public, no-signup services.

Provider capability matrix (verified live):

    provider          create  read    auth         sample domain
    ---------------   ------  -----   ----------   ------------------------
    mail.tm           201     200     Bearer       fldubai.com
    guerrillamail     200     200     sid_token    guerrillamailblock.com
    tempmail.io       200     200     Bearer       bwmyga.com
"""
import os
import re
import functools
import time
import secrets
import string
from typing import Optional, List, Dict, Any, Tuple, Callable

import requests


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MailboxError(RuntimeError):
    """Base class for temporary-mailbox failures."""


class NoProviderAvailable(MailboxError):
    """Every configured provider failed to issue a usable mailbox."""


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _random_local_part(length: int = 12) -> str:
    """Return a cryptographically random lowercase-alphanumeric local part for an address."""
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _random_password(length: int = 16) -> str:
    """Return a cryptographically random password suitable for provider account creation."""
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    return "".join(secrets.choice(alphabet) for _ in range(length))


# ---------------------------------------------------------------------------
# Backend: mail.tm
# ---------------------------------------------------------------------------

class _MailTmBackend:
    """mail.tm -- JSON REST, Bearer token auth."""

    name = "mail.tm"
    base = "https://api.mail.tm"

    def __init__(self, proxies: Optional[Dict[str, str]], timeout: int):
        self.proxies = proxies
        self.timeout = timeout
        self._token: Optional[str] = None
        self._address: Optional[str] = None

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    def create(self) -> str:
        r = requests.get(f"{self.base}/domains", proxies=self.proxies, timeout=self.timeout)
        r.raise_for_status()
        members = r.json().get("hydra:member") or []
        if not members:
            raise MailboxError("mail.tm returned no available domains")
        domain = members[0]["domain"]

        address = f"{_random_local_part()}@{domain}"
        password = _random_password()

        r = requests.post(
            f"{self.base}/accounts",
            json={"address": address, "password": password},
            proxies=self.proxies, timeout=self.timeout,
        )
        if r.status_code >= 300:
            raise MailboxError(f"mail.tm create failed: {r.status_code} {r.text[:120]}")

        r = requests.post(
            f"{self.base}/token",
            json={"address": address, "password": password},
            proxies=self.proxies, timeout=self.timeout,
        )
        if r.status_code >= 300:
            raise MailboxError(f"mail.tm token failed: {r.status_code} {r.text[:120]}")

        self._token = r.json()["token"]
        self._address = address
        return address

    def messages(self) -> List[Dict[str, Any]]:
        r = requests.get(
            f"{self.base}/messages",
            headers=self._headers(), proxies=self.proxies, timeout=self.timeout,
        )
        r.raise_for_status()
        out = []
        for m in r.json().get("hydra:member") or []:
            out.append({"id": m.get("id"), "subject": m.get("subject", "")})
        return out

    def body(self, message_id: Any) -> str:
        r = requests.get(
            f"{self.base}/messages/{message_id}",
            headers=self._headers(), proxies=self.proxies, timeout=self.timeout,
        )
        r.raise_for_status()
        j = r.json()
        # mail.tm returns `html` as a list of HTML strings; normalize before join.
        raw_html = j.get("html") or ""
        if isinstance(raw_html, list):
            raw_html = "\n".join(str(part) for part in raw_html if part)
        return "\n".join(filter(None, [str(j.get("subject") or ""), str(j.get("text") or ""), str(raw_html)]))


# ---------------------------------------------------------------------------
# Backend: tempmail.io
# ---------------------------------------------------------------------------

class _TempMailIoBackend:
    """tempmail.io -- JSON REST, Bearer token auth."""

    name = "tempmail.io"
    base = "https://api.internal.temp-mail.io/api/v3"

    def __init__(self, proxies: Optional[Dict[str, str]], timeout: int):
        self.proxies = proxies
        self.timeout = timeout
        self._token: Optional[str] = None
        self._address: Optional[str] = None

    def create(self) -> str:
        r = requests.get(f"{self.base}/domains", proxies=self.proxies, timeout=self.timeout)
        r.raise_for_status()
        payload = r.json()
        # Response shape has varied: a bare list, or {"domains": [{"name": ...}]}.
        domain_names: List[str] = []
        if isinstance(payload, dict):
            domains = payload.get("domains") or []
        elif isinstance(payload, list):
            domains = payload
        else:
            domains = []
        for item in domains:
            name = item.get("name") if isinstance(item, dict) else item
            if isinstance(name, str) and name.strip():
                domain_names.append(name.strip())
        preferred = os.environ.get("REGISTERHUB_TEMPMAIL_DOMAIN", "").strip().lower()
        domain = next(
            (name for name in domain_names if name.lower() == preferred),
            domain_names[0] if domain_names else None,
        )
        if not domain:
            raise MailboxError("tempmail.io returned no available domains")

        r = requests.post(
            f"{self.base}/email/new",
            json={"name": _random_local_part(), "domain": domain},
            proxies=self.proxies, timeout=self.timeout,
        )
        if r.status_code >= 300:
            raise MailboxError(f"tempmail.io create failed: {r.status_code} {r.text[:120]}")

        j = r.json()
        self._token = j.get("token")
        self._address = j.get("email")
        if not self._address:
            raise MailboxError("tempmail.io returned no address")
        return self._address

    def messages(self) -> List[Dict[str, Any]]:
        r = requests.get(
            f"{self.base}/email/{self._address}/messages",
            headers={"Authorization": f"Bearer {self._token}"},
            proxies=self.proxies, timeout=self.timeout,
        )
        r.raise_for_status()
        data = r.json()
        if isinstance(data, dict):
            data = data.get("messages") or []
        out = []
        for m in data or []:
            out.append({
                "id": m.get("id"),
                "subject": m.get("subject", ""),
                # 纯文本部分可能只有提示语，实际验证链接位于 HTML 的 href。
                "body": "\n".join(filter(None, (m.get("body_text"), m.get("body_html")))),
            })
        return out

    def body(self, message_id: Any) -> str:
        # tempmail.io returns bodies inline; no per-message fetch endpoint needed.
        for m in self.messages():
            if m.get("id") == message_id:
                return "\n".join(filter(None, [m.get("subject", ""), m.get("body", "")]))
        return ""


# ---------------------------------------------------------------------------
# Backend: Guerrilla Mail
# ---------------------------------------------------------------------------

class _GuerrillaMailBackend:
    """Guerrilla Mail -- query-string API, session-token auth (no signup)."""

    name = "guerrillamail"
    base = "https://api.guerrillamail.com/ajax.php"

    def __init__(self, proxies: Optional[Dict[str, str]], timeout: int):
        self.proxies = proxies
        self.timeout = timeout
        self._sid: Optional[str] = None
        self._address: Optional[str] = None

    def create(self) -> str:
        r = requests.get(
            f"{self.base}?f=get_email_address&ip=127.0.0.1&agent=autoregister",
            proxies=self.proxies, timeout=self.timeout,
        )
        r.raise_for_status()
        j = r.json()
        self._sid = j.get("sid_token")
        self._address = j.get("email_addr")
        if not (self._sid and self._address):
            raise MailboxError("guerrillamail returned no address/session")
        return self._address

    def messages(self) -> List[Dict[str, Any]]:
        # 续跑需要当前完整列表，增量 check_email 可能不再返回已读邮件。
        r = requests.get(
            self.base, params={"f": "get_email_list", "offset": 0, "sid_token": self._sid},
            proxies=self.proxies, timeout=self.timeout,
        )
        r.raise_for_status()
        payload = r.json()
        if payload.get("email") and payload["email"] != self._address:
            raise MailboxError("临时邮箱会话地址已变化")
        # 摘要可能截断验证链接，交由 read_message 获取原文。
        return [
            {"id": m["mail_id"], "subject": m.get("mail_subject", "")}
            for m in payload.get("list") or [] if m.get("mail_id") is not None
        ]

    def body(self, message_id: Any) -> str:
        r = requests.get(
            f"{self.base}?f=fetch_email&email_id={message_id}&sid_token={self._sid}",
            proxies=self.proxies, timeout=self.timeout,
        )
        r.raise_for_status()
        j = r.json()
        # 保留按钮链接，避免纯文本提取删除唯一的验证地址。
        raw = "\n".join(filter(None, [j.get("mail_subject", ""), j.get("mail_body", "")]))
        hrefs = re.findall(r"""(?i)href\s*=\s*["'](https?://[^"']+)["']""", raw)
        return "\n".join([re.sub(r"<[^>]+>", " ", raw), *hrefs])


class _MydisposableBackend:
    """Keyless, receive-only inboxes from mydisposable.email."""

    name = "mydisposable"
    base = "https://mydisposable.email"

    def __init__(self, proxies: Optional[Dict[str, str]], timeout: int):
        self.proxies = proxies
        self.timeout = timeout
        self._address: Optional[str] = None
        # Kept for DisposableMailClient.mailbox_session/resume_mailbox.
        self._token = ""

    def create(self) -> str:
        response = requests.get(
            self.base + "/api/v1/domains",
            proxies=self.proxies, timeout=self.timeout,
        )
        response.raise_for_status()
        domains = [
            str(name).strip()
            for name in (response.json().get("domains") or [])
            if isinstance(name, str) and "@" not in name and "." in name
        ]
        if not domains:
            raise MailboxError("mydisposable returned no available domains")
        preferred = os.environ.get("REGISTERHUB_MYDISPOSABLE_DOMAIN", "").strip().lower()
        domain = next((name for name in domains if name.lower() == preferred), domains[0])
        self._address = f"sichang{_random_local_part(10)}@{domain}"
        return self._address

    def messages(self) -> List[Dict[str, Any]]:
        response = requests.get(
            self.base + "/api/v1/inbox",
            params={"address": self._address},
            proxies=self.proxies, timeout=self.timeout,
        )
        response.raise_for_status()
        return [
            {"id": message.get("id"), "subject": message.get("subject", "")}
            for message in (response.json().get("messages") or [])
            if message.get("id") is not None
        ]

    def body(self, message_id: Any) -> str:
        response = requests.get(
            self.base + "/api/v1/inbox/message",
            params={"address": self._address, "id": message_id},
            proxies=self.proxies, timeout=self.timeout,
        )
        response.raise_for_status()
        message = response.json().get("message") or {}
        return "\n".join(filter(None, [
            message.get("subject", ""), message.get("text", ""), message.get("html", ""),
        ]))


class _MaildropBackend:
    """Public Maildrop inboxes read through their GraphQL API."""

    name = "maildrop"
    endpoint = "https://api.maildrop.cc/graphql"

    def __init__(self, proxies: Optional[Dict[str, str]], timeout: int):
        self.proxies = proxies
        self.timeout = timeout
        self._name: Optional[str] = None
        self._address: Optional[str] = None
        self._token = ""

    def create(self) -> str:
        self._name = "sichang" + _random_local_part(10)
        self._address = self._name + "@maildrop.cc"
        return self._address

    def _graphql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        response = requests.post(
            self.endpoint,
            json={"query": query, "variables": variables},
            proxies=self.proxies, timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            raise MailboxError("Maildrop GraphQL query failed")
        return payload.get("data") or {}

    def _mailbox(self) -> str:
        return self._name or (self._address or "").split("@", 1)[0]

    def messages(self) -> List[Dict[str, Any]]:
        data = self._graphql(
            "query Inbox($mailbox: String!) { "
            "inbox(mailbox: $mailbox) { id subject date headerfrom } }",
            {"mailbox": self._mailbox()},
        )
        return [
            {"id": item.get("id"), "subject": item.get("subject", "")}
            for item in (data.get("inbox") or [])
            if item.get("id") is not None
        ]

    def body(self, message_id: Any) -> str:
        data = self._graphql(
            "query Message($mailbox: String!, $id: String!) { "
            "message(mailbox: $mailbox, id: $id) { subject data html } }",
            {"mailbox": self._mailbox(), "id": message_id},
        )
        message = data.get("message") or {}
        return "\n".join(filter(None, [
            message.get("subject", ""), message.get("data", ""), message.get("html", ""),
        ]))


# ---------------------------------------------------------------------------
# Public client
# ---------------------------------------------------------------------------

_BACKENDS: Tuple[Callable[..., Any], ...] = (
    _MailTmBackend,
    _TempMailIoBackend,
    _GuerrillaMailBackend,
)

_EXTRA_BACKENDS: Tuple[Callable[..., Any], ...] = (
    _MydisposableBackend,
    _MaildropBackend,
)


# 等信统一计时：站点适配器直接调这两个方法，必须在这里打点，否则拿不到 wait_mail 数据。
def _timed_mail_wait(fn):
    @functools.wraps(fn)
    def _wrapper(*args, **kwargs):
        from core.stages import stage_timer

        with stage_timer("wait_mail"):
            return fn(*args, **kwargs)

    return _wrapper


class DisposableMailClient:
    """
    Zero-config temporary mailbox with automatic provider failover.

    Usage:
        client = DisposableMailClient()
        email = client.create_mailbox()          # e.g. "a1b2c3d4e5f6@fldubai.com"
        ... submit signup form with `email` ...
        code = client.poll_for_verification_code(timeout_secs=120)

    Args:
        proxy:      Optional proxy URL applied to all provider requests, e.g.
                    "http://127.0.0.1:8080". When omitted, the standard
                    HTTP_PROXY / HTTPS_PROXY environment variables are honoured.
        timeout:    Per-request timeout in seconds.
        providers:  Optional explicit backend ordering by name; defaults to the
                    built-in order (mail.tm -> tempmail.io -> guerrillamail).
    """

    def __init__(self, proxy: Optional[str] = None, timeout: int = 20,
                 providers: Optional[List[str]] = None):
        self.timeout = timeout
        self.proxies = {"http": proxy, "https": proxy} if proxy else None
        self.active_address: Optional[str] = None
        self.provider: Optional[str] = None
        self._backend = None
        self._attempts: List[str] = []
        self.last_read_error: Optional[str] = None

        registry = {b.name: b for b in (*_BACKENDS, *_EXTRA_BACKENDS)}
        names = providers if providers else [b.name for b in _BACKENDS]
        self._order = [registry[n] for n in names if n in registry]
        if not self._order:
            self._order = list(_BACKENDS)

    # -- lifecycle ---------------------------------------------------------

    def create_mailbox(self) -> str:
        """
        Acquire a fresh temporary mailbox.

        Tries each backend in order and returns the first usable address.
        Raises NoProviderAvailable if every provider fails -- it never returns
        a fabricated address.
        """
        errors: List[str] = []
        self._attempts = []

        for backend_cls in self._order:
            name = backend_cls.name
            self._attempts.append(name)
            try:
                backend = backend_cls(self.proxies, self.timeout)
                address = backend.create()
                if not address or "@" not in address:
                    raise MailboxError(f"{name} returned a malformed address: {address!r}")

                self._backend = backend
                self.active_address = address
                self.provider = name
                return address
            except Exception as e:
                errors.append(f"{name}: {type(e).__name__}: {str(e)[:110]}")
                continue

        detail = "\n  ".join(errors)
        raise NoProviderAvailable(
            "All temporary-mail providers failed. Tried:\n  " + detail +
            "\n\nHints: check network/proxy connectivity, or run "
            "`python main.py doctor` to diagnose the environment.\n"
            "If the target site requires a trusted mailbox, supply your own "
            "address via the site adapter instead of a disposable one."
        )

    # -- reading -----------------------------------------------------------

    def mailbox_session(self) -> Dict[str, str]:
        """仅供加密保存待验证任务使用。返回值含敏感信息，禁止记录日志。"""
        if not self.active_address or not self._backend:
            raise MailboxError("未建立临时邮箱会话")
        credential = (self._backend._sid if self.provider == "guerrillamail"
                      else self._backend._token)
        return {"address": self.active_address, "provider": self.provider, "credential": credential or ""}

    def resume_mailbox(self, session: Dict[str, str]) -> str:
        """恢复已有收件会话，禁止重新申请地址或切换服务商。"""
        name, address = session["provider"], session["address"]
        registry = {b.name: b for b in (*_BACKENDS, *_EXTRA_BACKENDS)}
        backend_cls = registry.get(name)
        if not backend_cls or not address or "@" not in address:
            raise MailboxError("临时邮箱会话无效")
        backend = backend_cls(self.proxies, self.timeout)
        backend._address = address
        if name == "guerrillamail":
            backend._sid = session["credential"]
        else:
            backend._token = session["credential"]
        self._backend, self.provider, self.active_address = backend, name, address
        return address

    def _read_error(self, exc: Exception) -> None:
        # 只暴露错误类型和状态码，URL 可能包含邮箱地址或会话凭据。
        status = getattr(getattr(exc, "response", None), "status_code", None)
        self.last_read_error = f"HTTP {status}" if status else type(exc).__name__

    def check_messages(self) -> List[Dict[str, Any]]:
        """Return the current inbox as a list of {id, subject, body?} dicts."""
        self.last_read_error = None
        if not self._backend:
            self.last_read_error = "NoMailbox"
            return []
        try:
            return self._backend.messages()
        except Exception as exc:
            # A transient read error must not abort an in-flight poll loop;
            # the caller retries on the next tick.
            self._read_error(exc)
            return []

    def read_message(self, message_id: Any) -> str:
        """Return the flattened text body of one message."""
        self.last_read_error = None
        if not self._backend:
            self.last_read_error = "NoMailbox"
            return ""
        try:
            return self._backend.body(message_id)
        except Exception as exc:
            self._read_error(exc)
            return ""

    # -- polling -----------------------------------------------------------

    @_timed_mail_wait
    def poll_for_verification_code(
        self,
        timeout_secs: int = 120,
        pattern: str = r"\b\d{4,8}\b",
        first_interval: float = 3.0,
        max_interval: float = 10.0,
    ) -> Optional[str]:
        """
        Poll the inbox until a code matching `pattern` arrives.

        Uses adaptive backoff -- fast on the first ticks (verification mail
        usually lands within seconds), then easing off to reduce request load.

        Returns the matched code, or None on timeout.
        """
        if not self._backend:
            raise MailboxError("create_mailbox() must be called before polling")

        deadline = time.time() + timeout_secs
        interval = first_interval
        seen: set = set()

        while time.time() < deadline:
            for msg in self.check_messages():
                mid = msg.get("id")
                if mid in seen:
                    continue

                excerpt = msg.get("body") or ""
                match = re.search(pattern, excerpt)
                if match:
                    seen.add(mid)
                    return match.group(0)
                full_text = self.read_message(mid)
                if full_text:
                    # Only mark message as seen once its full body was actually fetched
                    seen.add(mid)
                    if full_text != excerpt:
                        match = re.search(pattern, full_text)
                        if match:
                            return match.group(0)

            time.sleep(interval)
            interval = min(interval * 1.3, max_interval)

        return None

    @_timed_mail_wait
    def poll_for_verification_link(
        self,
        timeout_secs: int = 120,
        url_pattern: str = r'https?://[^\s"\'<>]+',
        first_interval: float = 3.0,
        max_interval: float = 10.0,
    ) -> Optional[str]:
        """Poll the inbox until a URL matching `url_pattern` arrives."""
        if not self._backend:
            raise MailboxError("create_mailbox() must be called before polling")

        deadline = time.time() + timeout_secs
        interval = first_interval
        seen: set = set()

        while time.time() < deadline:
            for msg in self.check_messages():
                mid = msg.get("id")
                if mid in seen:
                    continue

                excerpt = msg.get("body") or ""
                match = re.search(url_pattern, excerpt)
                if match:
                    seen.add(mid)
                    return match.group(0).rstrip(".,;)\"'")
                full_text = self.read_message(mid)
                if full_text:
                    # Only mark message as seen once its full body was actually fetched
                    seen.add(mid)
                    if full_text != excerpt:
                        match = re.search(url_pattern, full_text)
                        if match:
                            return match.group(0).rstrip(".,;)\"'")

            time.sleep(interval)
            interval = min(interval * 1.3, max_interval)

        return None
