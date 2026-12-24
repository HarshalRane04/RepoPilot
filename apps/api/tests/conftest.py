from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "packages" / "shared_contracts"))
sys.path.insert(0, str(ROOT / "packages" / "evals"))
sys.path.insert(0, str(ROOT / "packages" / "policy_engine"))
sys.path.insert(0, str(ROOT / "packages" / "llm_client"))
sys.path.insert(0, str(ROOT / "packages" / "github_client"))


@pytest.fixture
def dummy_pem():
    """PEM framing for parsing and redaction checks, with an intentionally invalid body."""
    def sample(label: str = "PRIVATE KEY") -> str:
        return f"-----BEGIN {label}-----\nsynthetic fixture only\n-----END {label}-----"

    return sample
