import subprocess
import sys
from pathlib import Path

import pytest

import config
import secrets_store
from config import (
    ICON_SIZE,
    ICON_SIZES_IOS,
    OPTIONAL_STEPS,
    PIPELINE_STEPS,
    SCREENSHOT_DEVICES,
)


def test_pipeline_and_asset_configuration_is_internally_consistent() -> None:
    assert len(PIPELINE_STEPS) == len(set(PIPELINE_STEPS))
    assert OPTIONAL_STEPS < set(PIPELINE_STEPS)
    assert PIPELINE_STEPS[-1] == "deploy"
    assert ICON_SIZE == 1024
    assert any(size == ICON_SIZE and idiom == "ios-marketing" for size, _, idiom, _ in ICON_SIZES_IOS)
    assert len(SCREENSHOT_DEVICES) == len(set(SCREENSHOT_DEVICES)) == 4


def test_importing_constants_reads_no_secret_and_a_used_secret_is_read_once() -> None:
    script = """
import secrets_store
real, reads = secrets_store.get_secret, []
def counted(service, account):
    reads.append(account)
    return real(service, account)
secrets_store.get_secret = counted
from config import PIPELINE_STEPS, STATE_FILE
print(reads)
from config import TEAM_ID
from config import TEAM_ID as again
print(reads, bool(TEAM_ID), TEAM_ID == again)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(config.__file__).parent, capture_output=True, text=True, check=True
    )
    assert result.stdout.splitlines() == ["[]", "['team_id'] True True"]


def test_settings_match_the_provider_and_unknown_names_are_refused() -> None:
    for name in ("TEAM_ID", "API_KEY_ID", "GITHUB_USER"):
        assert getattr(config, name) == secrets_store.get_secret(config.SERVICE_NAME, config.REQUIRED_SECRETS[name])
    assert config.CERTIFICATE_REPO == f"{config.GITHUB_USER}/app_store_certificates"
    assert config.SUPPORT_EMAIL_PREFIX
    with pytest.raises(AttributeError, match="NOT_A_SETTING"):
        getattr(config, "NOT_A_SETTING")


def test_validation_passes_when_present_and_names_every_absent_secret(monkeypatch, capsys) -> None:
    config.validate_secrets()
    monkeypatch.setitem(config.REQUIRED_SECRETS, "ABSENT_ONE", "no_such_app_publish_secret_1")
    monkeypatch.setitem(config.REQUIRED_SECRETS, "ABSENT_TWO", "no_such_app_publish_secret_2")
    try:
        with pytest.raises(SystemExit):
            config.validate_secrets()
    finally:
        vars(config).pop("ABSENT_ONE", None)
        vars(config).pop("ABSENT_TWO", None)
    output = capsys.readouterr().out
    assert "no_such_app_publish_secret_1" in output and "no_such_app_publish_secret_2" in output
