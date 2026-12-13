"""Importing app.main must not read settings; asking for the app must still fail fast."""
import importlib.util

import pytest

REQUIRED = ("SECRET_KEY", "ENVIRONMENT", "APP_DOMAIN", "APP_DATABASE_URL")


def _load_fresh_copy():
    spec = importlib.util.find_spec("app.main")
    assert spec is not None and spec.origin is not None
    probe = importlib.util.spec_from_file_location("app_main_probe", spec.origin)
    assert probe is not None and probe.loader is not None
    module = importlib.util.module_from_spec(probe)
    probe.loader.exec_module(module)
    return module


@pytest.fixture
def empty_env(monkeypatch, tmp_path):
    for name in REQUIRED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def test_importing_the_module_does_not_read_settings(empty_env):
    _load_fresh_copy()


def test_asking_for_the_app_without_settings_still_exits(empty_env):
    module = _load_fresh_copy()
    with pytest.raises(SystemExit):
        _ = module.app
