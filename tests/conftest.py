from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def profile() -> dict:
    return yaml.safe_load((ROOT / "profile.example.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def config() -> dict:
    return yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def rules(config) -> dict:
    return config["filters"]


@pytest.fixture(autouse=True)
def memvault(monkeypatch):
    """In-memory credential store so tests never touch the real OS keychain."""
    store: dict = {}

    class FakeKeyring:
        def get_password(self, service, name):
            return store.get((service, name))

        def set_password(self, service, name, value):
            store[(service, name)] = value

        def delete_password(self, service, name):
            store.pop((service, name), None)

    monkeypatch.setattr("jobagent.vault._kr", lambda: FakeKeyring())
    return store
