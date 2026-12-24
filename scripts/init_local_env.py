from __future__ import annotations

import argparse
import os
import re
import secrets
import tempfile
from pathlib import Path


LOCAL_DEFAULT_KEYS = {
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "GITHUB_WEBHOOK_SECRET",
    "SESSION_SECRET_KEY",
    "DEV_HEADER_AUTH_ENABLED",
    "GITHUB_WRITES_ENABLED",
    "MODEL_PROVIDER",
    "MODEL_NAME",
    "ALLOW_MODEL_FALLBACK",
    "REPOPILOT_RELEASE_PROFILE",
    "SANDBOX_BACKEND",
    "SANDBOX_RUNNER_TOKEN",
}

PLACEHOLDER_VALUES = {"", "placeholder", "change-me", "change-me-local-dev", "change-me-session-secret", "todo"}


def local_default_value(key: str) -> str:
    token = secrets.token_urlsafe(24)
    defaults = {
        "POSTGRES_PASSWORD": f"repopilot-local-postgres-{token}",
        "REDIS_PASSWORD": f"repopilot-local-redis-{token}",
        "GITHUB_WEBHOOK_SECRET": f"repopilot-local-webhook-{token}",
        "SESSION_SECRET_KEY": f"repopilot-local-session-{secrets.token_urlsafe(48)}",
        "DEV_HEADER_AUTH_ENABLED": "true",
        "GITHUB_WRITES_ENABLED": "false",
        "MODEL_PROVIDER": "mock",
        "MODEL_NAME": "mock-planner",
        "ALLOW_MODEL_FALLBACK": "false",
        "REPOPILOT_RELEASE_PROFILE": "oss-demo",
        "SANDBOX_BACKEND": "remote",
        "SANDBOX_RUNNER_TOKEN": f"repopilot-local-sandbox-{secrets.token_urlsafe(48)}",
    }
    return defaults[key]


# Match only assignment headers. Leave comments, interpolation, exports, quoting
# and multiline values to Compose instead of serializing a user's entire file.
HEADER = re.compile(r"^[ \t]*(?:export[ \t]+)?([a-zA-Z_][\w.-]*)[ \t]*[=:]", re.MULTILINE)


def value_spans(text: str) -> dict[str, tuple[int, int]]:
    positions = {}
    cursor = 0
    while match := HEADER.search(text, cursor):
        key = match[1]
        start = match.end()
        while start < len(text) and text[start] in " \t":
            start += 1
        if start < len(text) and text[start] in {"'", '"'}:
            quote = text[start]
            end = start + 1
            while end < len(text) and text[end] != quote:
                end += 2 if text[end] == "\\" else 1
            if end >= len(text):
                raise ValueError(f"Close the quoted value for {key} in the environment file. No changes made.")
            end += 1
        else:
            marker = text.find("\n", start)
            end = marker if marker >= 0 else len(text)
            comment = re.search(r"[ \t]+#", text[match.end():end])
            if comment:
                end = match.end() + comment.start()
                start = min(start, end)
            while end > start and text[end - 1] in " \t\r":
                end -= 1
        positions[key] = (start, end)
        # The next match must start after any quoted continuation lines.
        cursor = end
    return positions


def parse_env_values(text: str) -> dict[str, str]:
    return {key: text[start:end] for key, (start, end) in value_spans(text).items()}


def should_replace(value: str) -> bool:
    lowered = value.strip().strip('"').strip("'").lower()
    return lowered in PLACEHOLDER_VALUES or lowered.startswith("change-me-")


def render_env(template_text: str, existing_text: str) -> tuple[str, list[str], list[str]]:
    current = existing_text or template_text
    spans = value_spans(current)
    values = parse_env_values(template_text)
    changes = []
    missing = []
    written = []
    # Only populate missing or placeholder local defaults. Preserve the user's
    # value when the same key appears in a comment or inside another value.
    for key in sorted(LOCAL_DEFAULT_KEYS):
        if key not in spans:
            missing.append(f"{key}={local_default_value(key)}")
        else:
            start, end = spans[key]
            if existing_text and not should_replace(current[start:end]):
                continue
            changes.append((start, end, local_default_value(key)))
        written.append(key)
    for start, end, value in sorted(changes, reverse=True):
        current = current[:start] + value + current[end:]
    for key, default in values.items():
        if key not in spans and key not in LOCAL_DEFAULT_KEYS:
            missing.append(f"{key}={default}")
    if missing:
        newline = "\r\n" if "\r\n" in current else "\n"
        current += newline + newline.join(["# Added by make init-local-env", *missing, ""])
    return current, written, sorted(set(spans).intersection(LOCAL_DEFAULT_KEYS).difference(written))


def save_env(path: Path, rendered: str) -> None:
    target = path.resolve()
    # The temporary file is private from creation and on the same filesystem.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".env.", delete=False) as temp:
        name = Path(temp.name)
        try:
            temp.write(rendered.encode())
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(name, target)
        finally:
            name.unlink(missing_ok=True)


def initialize_env(*, template_path: Path, env_path: Path) -> dict[str, object]:
    if not template_path.is_file():
        raise FileNotFoundError(f"Template file not found: {template_path}")
    template_text = template_path.read_text(encoding="utf-8")
    existing_text = env_path.read_bytes().decode() if env_path.is_file() else ""
    rendered, written, preserved = render_env(template_text, existing_text)
    if rendered != existing_text:
        save_env(env_path, rendered)
    elif env_path.stat().st_mode & 0o077:
        env_path.chmod(0o600)
    return {
        "env_path": str(env_path),
        "template_path": str(template_path),
        "created": not bool(existing_text),
        "written": written,
        "preserved": preserved,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or repair the local .env for RepoPilot Docker Compose.")
    parser.add_argument("--template", default=".env.example", help="Template env file to read.")
    parser.add_argument("--env-file", default=".env", help="Local env file to create or update.")
    args = parser.parse_args()

    result = initialize_env(template_path=Path(args.template), env_path=Path(args.env_file))
    action = "created" if result["created"] else "updated"
    print(f"{action} {result['env_path']} from {result['template_path']}")
    if result["written"]:
        print("wrote local-safe values for: " + ", ".join(result["written"]))
    if result["preserved"]:
        print("preserved existing values for: " + ", ".join(result["preserved"]))
    print("Configure optional GitHub and model access in Settings or with make configure-runtime-secrets.")


if __name__ == "__main__":
    main()
