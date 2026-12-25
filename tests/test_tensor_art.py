import json

from sites.tensor_art import TensorArtAdapter


def test_tensor_art_extracts_click_tracking_link_only():
    email_html = """
    <img src="https://trick-noreply.tensor.art/track/open2/abc.gif">
    <a href="https://trick-noreply.tensor.art/track/click2/xyz.html?x=1&amp;y=2">Login Now</a>
    <a href="https://trick-noreply.tensor.art/track/unsubscribe.do?p=abc">unsubscribe</a>
    """
    link = TensorArtAdapter.extract_magic_link(email_html, "Login Now")
    assert link == "https://trick-noreply.tensor.art/track/click2/xyz.html?x=1&y=2"


def test_tensor_art_prefers_direct_callback_link():
    email_html = (
        '<a href="https://trick-noreply.tensor.art/track/click2/xyz.html">Login</a>'
        '<a href="https://api.tensor.art/user-web/signin/auth/callback?code=a&amp;state=b">Open</a>'
    )
    link = TensorArtAdapter.extract_magic_link(email_html)
    assert link == "https://api.tensor.art/user-web/signin/auth/callback?code=a&state=b"


def test_tensor_art_skips_email_already_used_for_same_site(tmp_path):
    out = tmp_path / "results"
    out.mkdir()
    (out / "accounts_meta.json").write_text(
        json.dumps({"by_site": {"tensor_art": {"used@outlook.com": {"created_at": "x"}}}}),
        encoding="utf-8",
    )
    adapter = TensorArtAdapter(None, None, {"output_dir": str(out)})
    assert adapter._email_used_for_site("used@outlook.com") is True
    assert adapter._email_used_for_site("new@outlook.com") is False
