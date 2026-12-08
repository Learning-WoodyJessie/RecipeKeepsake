"""
Purpose: Shared test setup that keeps the default test run fully offline.

What: a mock LLMProvider helper, fake secrets for every live service, and a guard that refuses
any outbound network connection during the default run.

How: pytest_configure runs before any test module is imported, so the fake secrets are in place
before scripts/serve.py calls load_dotenv() (which never overrides a variable that is already
set). The guard replaces socket.connect for internet sockets with one that raises.

Why: serve.py loads the real .env on import. Before this, a plain `pytest` read the live Supabase
`memories` table through /health, and a frozen JobDeps let three end-to-end tests call the real
OpenAI moderation and DALL-E APIs. Live-model evals (`-m evals`) are left untouched.
"""
import os
import socket
from unittest.mock import MagicMock

_FAKE_ENV = {
    "OPENAI_API_KEY": "sk-test-fake",
    "GEMINI_API_KEY": "test-fake",
    "SUPABASE_URL": "http://supabase.invalid",
    "SUPABASE_SERVICE_KEY": "test-fake-service-key",
    "SUPABASE_ANON_KEY": "test-fake-anon-key",
    "SUPABASE_JWT_SECRET": "test-fake-jwt-secret-at-least-32-bytes-long",
    "RESEND_API_KEY": "",
    "ADMIN_SECRET": "",
}


class LiveNetworkBlocked(RuntimeError):
    """A test tried to reach a real service. Mock the call instead."""


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_INTERNET = (socket.AF_INET, socket.AF_INET6)


def _refuse(address):
    raise LiveNetworkBlocked(
        f"Test tried to open a network connection to {address!r}. "
        "Tests must not reach live services: mock the client or the call."
    )


def _guarded_connect(self, address):
    if self.family in _INTERNET:
        _refuse(address)
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    if self.family in _INTERNET:
        _refuse(address)
    return _real_connect_ex(self, address)


def _running_evals(config) -> bool:
    markexpr = config.getoption("markexpr", "") or ""
    return "evals" in markexpr and "not evals" not in markexpr


def pytest_configure(config):
    if _running_evals(config):
        return
    os.environ.update(_FAKE_ENV)
    os.environ.pop("ENV", None)
    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex


def provider(response_text: str):
    """Build a mock LLMProvider that returns response_text from .generate()."""
    mock = MagicMock()
    mock.generate.return_value = response_text
    return mock
