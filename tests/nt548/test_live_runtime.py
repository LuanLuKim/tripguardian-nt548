import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "nt548" / "live_runtime.py"
SPEC = importlib.util.spec_from_file_location("live_runtime", SCRIPT)
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


@pytest.fixture
def config():
    return {
        "data_s3_uri": "s3://nt548-private/demo/releases/",
        "AGENT_BASE_URL": "https://example.org/v1",
        "AGENT_MODEL": "real-model",
        "AGENT_API_KEY": "demo-secret$123",
    }


def test_live_config_writes_only_agent_credentials(tmp_path, config):
    env_file = tmp_path / "agent.env"

    uri = runtime.prepare(json.dumps(config), env_file)

    assert uri == "s3://nt548-private/demo/releases/"
    assert env_file.read_text() == (
        "AGENT_BASE_URL=https://example.org/v1\n"
        "AGENT_MODEL=real-model\n"
        "AGENT_API_KEY=demo-secret$123\n"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("AGENT_BASE_URL", "http://example.org/v1"),
        ("AGENT_API_KEY", "secret\nDATABASE_URL=postgresql://example.org"),
        ("data_s3_uri", "s3://nt548-private"),
    ],
)
def test_bad_settings_create_no_env_file(tmp_path, config, field, value):
    env_file = tmp_path / "agent.env"
    config[field] = value

    with pytest.raises(ValueError, match=field):
        runtime.prepare(json.dumps(config), env_file)

    assert not env_file.exists()
