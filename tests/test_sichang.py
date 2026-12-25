"""思畅 AI 适配器的离线回归，不访问真实站点和邮箱。"""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.mail_client import DisposableMailClient
from sites import discover_adapters
from sites.sichang import SichangAdapter


ORIGIN = SichangAdapter.ORIGIN
LINK = ORIGIN + "/verify-email?token=unit-test"
EMAIL = "account@example.test"
PASSWORD = "test-only-password"


def response(status, data):
    return SimpleNamespace(status=status, json=lambda: data)


def post_result(status, data):
    return nullcontext(SimpleNamespace(value=response(status, data)))


def test_sichang_discovery():
    assert discover_adapters()["sichang"] is SichangAdapter


@pytest.mark.parametrize("link", [
    "https://sichang.xyz.example.test/verify-email?token=wrong",
    "https://sichang.xyz@example.test/verify-email?token=wrong",
    "https://other.sichang.xyz/verify-email?token=wrong",
    "http://sichang.xyz/verify-email?token=wrong",
    ORIGIN + "/reset-password?token=wrong",
    ORIGIN + "/verify-email?not_token=wrong",
    ORIGIN + "/verify-email?token=%20",
    ORIGIN + "/verify-email?token=a&token=b",
    ORIGIN + "/verify-email?token=a&token=",
])
def test_reject_unrelated_or_ambiguous_links(link):
    assert SichangAdapter._verification_link(link) is None


def test_mail_html_and_inline_body():
    adapter = SichangAdapter(None, None)
    adapter.mail_client = Mock()
    adapter.mail_client.check_messages.return_value = [
        {"body": f'<a href="{ORIGIN}/reset?token=ignore">重置</a>'},
        {"id": "m", "body": f'<a href="{LINK}&amp;src=mail">验证</a>'},
    ]
    assert adapter._wait_for_verification_link() == LINK + "&src=mail"
    adapter.mail_client.read_message.assert_not_called()


def test_retry_empty_body(monkeypatch):
    adapter = SichangAdapter(None, None)
    adapter.mail_client = Mock()
    adapter.mail_client.check_messages.return_value = [{"id": "m"}]
    adapter.mail_client.read_message.side_effect = ["", LINK]
    monkeypatch.setattr("sites.sichang.time.sleep", lambda _: None)
    assert adapter._wait_for_verification_link(timeout_s=1) == LINK
    assert adapter.mail_client.read_message.call_count == 2


def test_confirmation_requires_same_origin_post():
    page = Mock()
    adapter = SichangAdapter(page, Mock())
    path = "/api/auth/verify-email/confirm"
    adapter._expect_post(path)
    matches = page.expect_response.call_args.args[0]
    assert matches(Mock(url=ORIGIN + path, request=Mock(method="POST")))
    assert not matches(Mock(url=ORIGIN + path, request=Mock(method="GET")))
    assert not matches(Mock(url="https://example.test" + path, request=Mock(method="POST")))


def test_verification_rejects_expired_link_without_login():
    page = Mock()
    adapter = SichangAdapter(page, Mock())
    adapter._expect_post = Mock(return_value=post_result(400, {"error": "expired"}))
    assert not adapter._verify_email(LINK)
    page.goto.assert_called_once()
    page.locator.assert_not_called()


def test_verification_does_not_open_password_reset():
    page = Mock()
    adapter = SichangAdapter(page, Mock())
    assert not adapter._verify_email(ORIGIN + "/reset-password?token=wrong")
    page.goto.assert_not_called()


def test_user_confirmation_timeout_never_submits():
    page = Mock(url=SichangAdapter.SIGNUP_URL)
    page.wait_for_function.side_effect = TimeoutError
    adapter = SichangAdapter(page, Mock())
    assert not adapter.submit_and_confirm()
    page.expect_response.assert_not_called()
    page.locator.assert_not_called()
    assert not adapter.account_data


def test_headless_does_not_consume_mailbox(monkeypatch, tmp_path):
    monkeypatch.setenv("RH_OVERRIDE_HEADLESS", "true")
    page = Mock(url=SichangAdapter.SIGNUP_URL)
    adapter = SichangAdapter(page, Mock(), {"output_dir": str(tmp_path)})
    adapter.safe_navigate = Mock()
    adapter.prepare_identity = Mock()
    assert not adapter.run()
    adapter.prepare_identity.assert_not_called()
    page.expect_response.assert_not_called()


@pytest.fixture
def ready(tmp_path):
    page = Mock(url=SichangAdapter.SIGNUP_URL)
    fields = {name: Mock() for name in ("form #email", "form #password", "form #confirm")}
    fields["form #email"].input_value.return_value = EMAIL
    fields["form #password"].input_value.return_value = PASSWORD
    fields["form #confirm"].input_value.return_value = PASSWORD
    fields['form button[type="submit"]'] = Mock()
    page.locator.side_effect = fields.__getitem__
    adapter = SichangAdapter(page, Mock(), {"output_dir": str(tmp_path)})
    adapter._identity = {"email": EMAIL, "password": PASSWORD, "username": "tester"}
    adapter._wait_for_turnstile = Mock(return_value=True)
    adapter._expect_post = Mock(return_value=post_result(201, {"emailSent": True}))
    adapter._wait_for_verification_link = Mock(return_value=LINK)
    adapter._resend_verification = Mock(return_value=True)
    adapter._verify_email = Mock(return_value=True)
    adapter._login_and_confirm_session = Mock(return_value=True)
    return adapter


def test_changed_form_stops_before_submission(ready):
    ready.page.locator("form #confirm").input_value.return_value = "changed"
    assert not ready.submit_and_confirm()
    ready._expect_post.assert_not_called()
    assert not ready.account_data


def test_failed_navigation_does_not_log_credentials_or_token(ready, monkeypatch, capsys):
    monkeypatch.setenv("RH_OVERRIDE_HEADLESS", "false")
    ready.safe_navigate = Mock()
    ready.prepare_identity = Mock(return_value=ready._identity)
    ready.fill_form = Mock(return_value=True)
    ready._verify_email.side_effect = RuntimeError(f"{LINK} {PASSWORD}")
    assert not ready.run()
    output = capsys.readouterr().out
    assert LINK not in output and PASSWORD not in output
    assert not ready.account_data
    ready._login_and_confirm_session.assert_not_called()


@pytest.mark.parametrize("status, data", [
    (400, {"emailSent": True}), (302, {"emailSent": True}), (200, None),
    (200, {}), (200, {"emailSent": "true"}), (200, {"emailSent": True, "error": "rejected"}),
])
def test_invalid_registration_response_never_counts(ready, status, data):
    ready._expect_post.return_value = post_result(status, data)
    assert not ready.submit_and_confirm()
    ready._wait_for_verification_link.assert_not_called()
    assert not ready.account_data


def test_registration_rejection_reports_only_safe_detail(ready, capsys):
    detail = f"地址格式错误 {EMAIL} {PASSWORD} {LINK}"
    ready._expect_post.return_value = post_result(400, {"error": detail})
    assert not ready.submit_and_confirm()
    output = capsys.readouterr().out
    assert "地址格式错误" in output
    assert EMAIL not in output and PASSWORD not in output and LINK not in output


@pytest.mark.parametrize("sent", [True, False])
def test_resend_at_most_once_without_second_registration(ready, sent):
    ready._expect_post.return_value = post_result(200, {"emailSent": sent})
    ready._wait_for_verification_link.return_value = None
    assert not ready.submit_and_confirm()
    ready._resend_verification.assert_called_once_with(EMAIL)
    ready.page.locator('form button[type="submit"]').click.assert_called_once()
    ready._verify_email.assert_not_called()
    assert not ready.account_data


@pytest.mark.parametrize("verified, logged_in", [(False, False), (True, False), (True, True)])
def test_credentials_released_only_after_verified_session(ready, verified, logged_in):
    ready._verify_email.return_value = verified
    ready._login_and_confirm_session.return_value = logged_in
    assert ready.submit_and_confirm() == (verified and logged_in)
    if not verified:
        ready._login_and_confirm_session.assert_not_called()
    assert ready.account_data == (ready._identity if verified and logged_in else {})


@pytest.mark.parametrize("path, status, actual, ok", [
    ("/chat", 200, EMAIL.upper(), True),
    ("/chat?new=true", 200, EMAIL, True),
    ("/chat", 401, EMAIL, False),
    ("/chat", 200, None, False),
    ("/chat", 200, "another@example.test", False),
    ("/login?next=/chat", 200, EMAIL, False),
    ("/waitlist", 200, EMAIL, False),
])
def test_workspace_and_session_are_both_required(path, status, actual, ok):
    page = Mock(url=ORIGIN + path)
    context = Mock()
    context.request.get.return_value = response(status, {"user": {"email": actual}})
    adapter = SichangAdapter(page, context)
    adapter._fill_credentials = Mock(return_value=True)
    assert adapter._login_and_confirm_session(EMAIL, PASSWORD) is ok
    assert context.request.get.call_args.args == (ORIGIN + "/api/auth/session",)
    assert context.request.get.call_args.kwargs["max_redirects"] == 0


@pytest.mark.parametrize("provider", ["mail.tm", "tempmail.io", "guerrillamail"])
def test_resume_single_mail_session(provider):
    state = {"address": EMAIL, "provider": provider, "credential": "local-test"}
    client = DisposableMailClient()
    assert client.resume_mailbox(state) == EMAIL
    assert client.mailbox_session() == state


def test_encrypted_resume_does_not_register_or_resend(ready, tmp_path, monkeypatch):
    monkeypatch.setenv("REGISTERHUB_SECRET_KEY_FILE", str(tmp_path / "keys" / "test.key"))
    monkeypatch.setenv("RH_OVERRIDE_HEADLESS", "true")
    state = {"address": EMAIL, "provider": "tempmail.io", "credential": "mail-test-only"}
    ready.mail_client = DisposableMailClient()
    ready.mail_client.resume_mailbox(state)
    ready._wait_for_verification_link.return_value = None
    assert not ready.submit_and_confirm()
    pending = ready._pending.read_text()
    assert EMAIL not in pending and PASSWORD not in pending and state["credential"] not in pending
    assert not ready.account_data
    second = SichangAdapter(Mock(), Mock(), ready.config)
    second._wait_for_verification_link = Mock(return_value=None)
    second._resend_verification = Mock()
    second.safe_navigate = Mock()
    assert not second.run()
    second.safe_navigate.assert_not_called()
    second._resend_verification.assert_not_called()
    assert second.mail_client.mailbox_session() == state
    second._wait_for_verification_link.return_value = LINK
    second._verify_email = Mock(return_value=True)
    second._login_and_confirm_session = Mock(return_value=False)
    assert not second.run()
    assert second._pending.exists() and not second.account_data
    third = SichangAdapter(Mock(), Mock(), ready.config)
    third._wait_for_verification_link = Mock()
    third._login_and_confirm_session = Mock(return_value=True)
    assert third.run()
    third._wait_for_verification_link.assert_not_called()
    third._login_and_confirm_session.assert_called_once_with(EMAIL, PASSWORD)
    assert third.account_data == ready._identity
    assert not third._pending.exists()


def test_mail_html_alongside_text_and_transient_error(monkeypatch):
    client = DisposableMailClient()
    client.resume_mailbox({"address": EMAIL, "provider": "tempmail.io", "credential": "test"})
    failed = Mock()
    failed.raise_for_status.side_effect = TimeoutError("do not log private content")
    ok = Mock()
    ok.json.return_value = [{"id": 1, "body_text": "See the button", "body_html": f'<a href="{LINK}">Go</a>'}]
    monkeypatch.setattr("core.mail_client.requests.get", Mock(side_effect=[failed, ok]))
    assert client.check_messages() == []
    assert client.last_read_error == "TimeoutError"
    body = client.check_messages()[0]["body"]
    assert client.last_read_error is None
    assert "See the button" in body and SichangAdapter._verification_link(body) == LINK


def test_guerrilla_reads_full_link_instead_of_excerpt(monkeypatch):
    client = DisposableMailClient()
    client.resume_mailbox({"address": EMAIL, "provider": "guerrillamail", "credential": "test"})
    listing, message = Mock(), Mock()
    listing.json.return_value = {
        "email": EMAIL, "list": [{"mail_id": 2, "mail_excerpt": LINK[:-3]}],
    }
    message.json.return_value = {"mail_body": f'<a href="{LINK}">验证邮箱</a>'}
    get = Mock(side_effect=[listing, message])
    monkeypatch.setattr("core.mail_client.requests.get", get)
    adapter = SichangAdapter(None, None)
    adapter.mail_client = client
    assert adapter._wait_for_verification_link(timeout_s=1) == LINK
    assert get.call_args_list[0].kwargs["params"]["f"] == "get_email_list"
    assert get.call_count == 2


def test_wrong_mail_session_fails_closed(monkeypatch):
    client = DisposableMailClient()
    client.resume_mailbox({"address": EMAIL, "provider": "guerrillamail", "credential": "test"})
    res = Mock()
    res.json.return_value = {"email": "other@example.test", "list": [{"mail_id": "private"}]}
    monkeypatch.setattr("core.mail_client.requests.get", Mock(return_value=res))
    assert client.check_messages() == []
    assert client.last_read_error == "MailboxError"
