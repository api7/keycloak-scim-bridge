"""The config file contract: config.example.yaml parses, mistakes are refused."""

from pathlib import Path

import pytest
import yaml

from keycloak_scim_bridge.config import ConfigError, load, parse

EXAMPLE = Path(__file__).resolve().parents[2] / "config.example.yaml"


def test_example_config_parses():
    cfg = load(str(EXAMPLE))
    assert cfg.keycloak.client_secret.env == "KEYCLOAK_CLIENT_SECRET"
    assert [t.type for t in cfg.targets] == ["aisix"]


def _base():
    return yaml.safe_load(EXAMPLE.read_text())


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda c: c["keycloak"].update(unknown=1), "unknown key"),
        (lambda c: c["keycloak"].update(client_secret="plain"), "must be a mapping"),
        (lambda c: c["keycloak"].update(client_secret={"env": "A", "file": "/b"}), "exactly one"),
        (lambda c: c["targets"][0].update(type="other"), "must be one of"),
        (lambda c: c["targets"][0].update(groups=["eng"]), "starts with /"),
        (lambda c: c.update(sync={"interval_seconds": 0}), "positive integer"),
        (lambda c: c["targets"].append(dict(c["targets"][0])), "duplicate target name"),
    ],
)
def test_invalid_config_is_refused(mutate, message):
    raw = _base()
    mutate(raw)
    with pytest.raises(ConfigError, match=message):
        parse(raw)
