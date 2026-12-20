import pytest

from scripts import workspace_smoke as smoke


def page(state="loaded", base="http://localhost:8021"):
    return f'<body data-api-base="{base}"><main data-workspace-state="{state}">RepoPilot</main></body>'.encode()


def test_ready_requires_an_actual_workspace_on_the_expected_port():
    assert smoke.verify_page(8021, page())
    for state in ("unavailable", "offline"):
        with pytest.raises(RuntimeError, match="INTERNAL_API_URL"):
            smoke.verify_page(8021, page(state))
    with pytest.raises(ValueError, match="published API port"):
        smoke.verify_page(8021, page(base="http://127.0.0.1:8000"))
    with pytest.raises(ValueError, match="web image"):
        smoke.verify_page(8021, b'<title>RepoPilot</title><script>data-workspace-state="loaded"</script>')


def test_sign_in_requires_a_configured_endpoint_without_following_the_link(monkeypatch):
    result = {"status": "placeholder", "authorize_url": None}

    def fake_call(port, path):
        assert (port, path) == (8021, "/auth/github/login")
        return result

    monkeypatch.setattr(smoke, "call", fake_call)
    with pytest.raises(ValueError, match="GitHub OAuth"):
        smoke.verify_page(8021, page("signin"))
    result.update(status="configured", authorize_url="https://github.com/login/oauth/authorize")
    assert smoke.verify_page(8021, page("signin")) is False
