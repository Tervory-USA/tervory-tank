"""Trigger's chat bot uses Tervory's sign-up privacy terms (founder, 7 Dec 2026)."""
import trigger_widget


def test_chat_bot_points_to_the_sign_up_terms_unless_the_client_saved_its_own(monkeypatch):
    monkeypatch.delenv('CLIENT_SIGNON_TERMS_URL', raising=False)
    monkeypatch.delenv('CLIENT_SIGNON_TERMS_VERSION', raising=False)
    assert trigger_widget.privacy({}) is None
    monkeypatch.setenv('CLIENT_SIGNON_TERMS_URL', 'https://tervory.example/terms')
    assert trigger_widget.privacy({}) is None  # no published version yet
    monkeypatch.setenv('CLIENT_SIGNON_TERMS_VERSION', '2026-12-07')
    notice, version = trigger_widget.privacy({})
    assert notice.endswith('Privacy terms: https://tervory.example/terms') and version == 'tervory-2026-12-07'
    own = {'privacy_notice': 'placeholder client notice', 'notice_version': 'v3'}
    assert trigger_widget.privacy(own) == ('placeholder client notice', 'v3')
    monkeypatch.setenv('CLIENT_SIGNON_TERMS_URL', 'http://tervory.example/terms')
    assert trigger_widget.privacy({}) is None
