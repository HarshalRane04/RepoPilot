from __future__ import annotations

from pathlib import Path

from scripts.init_local_env import initialize_env, parse_env_values


def write_template(path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "POSTGRES_PASSWORD=",
                "REDIS_PASSWORD=",
                "GITHUB_WEBHOOK_SECRET=",
                "SESSION_SECRET_KEY=",
                "DEV_HEADER_AUTH_ENABLED=false",
                "GITHUB_WRITES_ENABLED=false",
                "MODEL_PROVIDER=mock",
                "MODEL_NAME=mock-planner",
                "MODEL_API_KEY=",
                "GITHUB_APP_ID=",
                "GITHUB_CLIENT_SECRET=",
                "REPOPILOT_RELEASE_PROFILE=oss-demo",
                "ALLOW_MODEL_FALLBACK=false",
                "SANDBOX_BACKEND=docker",
                "SANDBOX_RUNNER_TOKEN=",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def test_init_local_env_creates_local_safe_env_without_live_credentials(tmp_path: Path) -> None:
    template = tmp_path / ".env.example"
    env_file = tmp_path / ".env"
    write_template(template)

    result = initialize_env(template_path=template, env_path=env_file)
    values = parse_env_values(env_file.read_text(encoding="utf-8"))

    assert result["created"] is True
    assert values["POSTGRES_PASSWORD"].startswith("repopilot-local-postgres-")
    assert values["REDIS_PASSWORD"].startswith("repopilot-local-redis-")
    assert values["GITHUB_WEBHOOK_SECRET"].startswith("repopilot-local-webhook-")
    assert values["SESSION_SECRET_KEY"].startswith("repopilot-local-session-")
    assert values["DEV_HEADER_AUTH_ENABLED"] == "true"
    assert values["GITHUB_WRITES_ENABLED"] == "false"
    assert values["MODEL_PROVIDER"] == "mock"
    assert values["MODEL_NAME"] == "mock-planner"
    assert values["ALLOW_MODEL_FALLBACK"] == "false"
    assert values["REPOPILOT_RELEASE_PROFILE"] == "oss-demo"
    assert values["SANDBOX_BACKEND"] == "remote"
    assert values["SANDBOX_RUNNER_TOKEN"].startswith("repopilot-local-sandbox-")
    assert env_file.stat().st_mode & 0o077 == 0
    assert values["MODEL_API_KEY"] == ""
    assert values["GITHUB_APP_ID"] == ""
    assert values["GITHUB_CLIENT_SECRET"] == ""


def test_init_local_env_preserves_existing_non_placeholder_values(tmp_path: Path) -> None:
    template = tmp_path / ".env.example"
    env_file = tmp_path / ".env"
    write_template(template)
    env_file.write_text(
        "\n".join(
            [
                "POSTGRES_PASSWORD=custom-postgres",
                "REDIS_PASSWORD=placeholder",
                "SESSION_SECRET_KEY=custom-session",
                "GITHUB_WEBHOOK_SECRET=",
                "MODEL_API_KEY=sk-existing-provider-key",
                "CUSTOM_LOCAL_SETTING=keep-me",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = initialize_env(template_path=template, env_path=env_file)
    values = parse_env_values(env_file.read_text(encoding="utf-8"))

    assert "POSTGRES_PASSWORD" in result["preserved"]
    assert "SESSION_SECRET_KEY" in result["preserved"]
    assert values["POSTGRES_PASSWORD"] == "custom-postgres"
    assert values["SESSION_SECRET_KEY"] == "custom-session"
    assert values["MODEL_API_KEY"] == "sk-existing-provider-key"
    assert values["CUSTOM_LOCAL_SETTING"] == "keep-me"
    assert values["REDIS_PASSWORD"].startswith("repopilot-local-redis-")
    assert values["GITHUB_WEBHOOK_SECRET"].startswith("repopilot-local-webhook-")


def test_repair_preserves_multiline_comments_format_and_custom_export_values(tmp_path: Path) -> None:
    template = tmp_path / ".env.example"
    write_template(template)
    env = tmp_path / ".env"
    prefixed = (
        "# Project (keep this)\r\nexport POSTGRES_PASSWORD='custom#literal' # retained\r\n"
        "OTHER='one line\r\nREDIS_PASSWORD=not-a-setting\r\nlast line'\r\n"
        "SESSION_SECRET_KEY: custom-session\r\nMODEL_PROVIDER=custom\r\n"
    )
    env.write_bytes((prefixed + "REDIS_PASSWORD=  placeholder  # service\r\nGITHUB_WEBHOOK_SECRET= # update\r\n").encode())
    first = initialize_env(template_path=template, env_path=env)
    after = env.read_bytes()
    assert after.startswith(prefixed.encode())
    assert "REDIS_PASSWORD" in first["written"] and "SESSION_SECRET_KEY" in first["preserved"]
    assert b"REDIS_PASSWORD=  repopilot-local-redis-" in after
    assert b"  # service\r\n" in after and b" # update\r\n" in after
    assert b"\n" not in after.replace(b"\r\n", b"")
    inode = env.stat().st_ino
    second = initialize_env(template_path=template, env_path=env)
    assert second["written"] == [] and env.stat().st_ino == inode and env.read_bytes() == after


def test_incomplete_value_does_not_destroy_existing_configuration(tmp_path: Path) -> None:
    import pytest

    template = tmp_path / ".env.example"
    write_template(template)
    env = tmp_path / ".env"
    value = "USER_NOTE='unclosed\nPOSTGRES_PASSWORD=\n"
    env.write_text(value)
    with pytest.raises(ValueError, match="USER_NOTE"):
        initialize_env(template_path=template, env_path=env)
    assert env.read_text() == value


def test_interrupted_repair_leaves_the_original_file_intact(tmp_path: Path, monkeypatch) -> None:
    import pytest

    template = tmp_path / ".env.example"
    write_template(template)
    env = tmp_path / ".env"
    env.write_text("REDIS_PASSWORD=placeholder\n")

    def interrupted(*_):
        raise OSError("no space")

    monkeypatch.setattr("scripts.init_local_env.os.replace", interrupted)
    with pytest.raises(OSError, match="no space"):
        initialize_env(template_path=template, env_path=env)
    assert env.read_text() == "REDIS_PASSWORD=placeholder\n"
    assert set(tmp_path.iterdir()) == {template, env}
