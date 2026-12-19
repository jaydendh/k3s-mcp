import os
from types import SimpleNamespace

import pytest
from kubernetes import config

# app.main reads these when it is imported. Tests must never use the real ones.
os.environ["MCP_TOKEN"] = "test-token"
config.load_incluster_config = lambda *args, **kwargs: None

from app import main  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    """fake("v1", list_node=[...]) makes main.v1.list_node() return those items.

    Pass an exception instead of a list to make the call fail.
    Returns the list of keyword arguments each call received.
    """

    def install(api_name, **responses):
        calls = []

        def respond_with(response):
            def call(*args, **kwargs):
                calls.append(kwargs)
                if isinstance(response, Exception):
                    raise response
                return SimpleNamespace(items=response)

            return call

        api = SimpleNamespace(**{name: respond_with(r) for name, r in responses.items()})
        monkeypatch.setattr(main, api_name, api, raising=False)
        return calls

    return install
