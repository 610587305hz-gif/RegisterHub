import base64
import json

from sites.echopai import EchoPaiAdapter


def _jwt(payload):
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJFZERTQSJ9.{body}.sig"


def test_echopai_skips_email_used_for_same_site(tmp_path):
    out = tmp_path / "results"
    out.mkdir()
    (out / "accounts_meta.json").write_text(
        json.dumps({"by_site": {"echopai": {"used@outlook.com": {"created_at": "x"}}}}),
        encoding="utf-8",
    )
    adapter = EchoPaiAdapter(None, None, {"output_dir": str(out)})
    assert adapter._email_used_for_site("used@outlook.com") is True
    assert adapter._email_used_for_site("new@outlook.com") is False


def test_echopai_decodes_jwt_subject():
    payload = {"sub": "7b587894-b9d9-4ff5-b669-3b8cbdb0792d", "kind": "user"}
    assert EchoPaiAdapter._jwt_payload(_jwt(payload))["sub"] == payload["sub"]
    assert EchoPaiAdapter._jwt_payload("not-a-jwt") == {}


def test_echopai_me_must_match_email_and_uid():
    me = {
        "user_id": "uid-1",
        "email": "user@outlook.com",
        "tier": "trial",
        "trial_days_left": 6,
    }
    assert EchoPaiAdapter._me_matches(me, "user@outlook.com", "uid-1") is True
    assert EchoPaiAdapter._me_matches(me, "other@outlook.com", "uid-1") is False
    assert EchoPaiAdapter._me_matches(me, "user@outlook.com", "uid-2") is False


def test_echopai_extracts_six_digit_mail_code():
    message = {
        "subject": "【EchoPai】邮箱验证码",
        "text": "您的 EchoPai 邮箱验证码是：060555\n\n此验证码 10 分钟内有效。",
    }
    assert EchoPaiAdapter._verification_code_from_message(message) == "060555"
    assert EchoPaiAdapter._verification_code_from_message(
        {"subject": "其他邮件", "text": "验证码 123456"}
    ) == ""
