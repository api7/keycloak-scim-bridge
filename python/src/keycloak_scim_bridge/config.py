"""Loads and validates the config file described by config.example.yaml."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

TARGET_TYPES = ("aisix",)
LOG_LEVELS = ("debug", "info", "warning", "error")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class SecretRef:
    """A secret read from an environment variable or a file, never from the config itself."""

    env: str | None = None
    file: str | None = None

    def resolve(self, where: str) -> str:
        if self.env is not None:
            value = os.environ.get(self.env)
            if not value:
                raise ConfigError(f"{where}: environment variable {self.env} is not set or empty")
            return value
        try:
            value = Path(self.file).read_text().strip()
        except OSError as e:
            raise ConfigError(f"{where}: cannot read {self.file}: {e}") from e
        if not value:
            raise ConfigError(f"{where}: file {self.file} is empty")
        return value


@dataclass(frozen=True)
class KeycloakConfig:
    url: str
    realm: str
    client_id: str
    client_secret: SecretRef
    ca_file: str | None = None


@dataclass(frozen=True)
class TargetConfig:
    name: str
    type: str
    scim_url: str
    token: SecretRef
    groups: tuple[str, ...] | None = None
    ca_file: str | None = None


@dataclass(frozen=True)
class Config:
    keycloak: KeycloakConfig
    targets: tuple[TargetConfig, ...]
    interval_seconds: int = 300
    dry_run: bool = False
    log_level: str = "info"


def _mapping(value: Any, where: str, allowed: set[str], required: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: must be a mapping")
    unknown = set(value) - allowed
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
    missing = required - set(value)
    if missing:
        raise ConfigError(f"{where}: missing key(s): {', '.join(sorted(missing))}")
    return value


def _str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: must be a non-empty string")
    return value


def _secret(value: Any, where: str) -> SecretRef:
    m = _mapping(value, where, {"env", "file"}, set())
    if len(m) != 1:
        raise ConfigError(f"{where}: set exactly one of env or file")
    if "env" in m:
        return SecretRef(env=_str(m["env"], f"{where}.env"))
    return SecretRef(file=_str(m["file"], f"{where}.file"))


def _url(value: Any, where: str) -> str:
    url = _str(value, where)
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"{where}: must start with http:// or https://")
    return url.rstrip("/")


def _optional_str(m: dict, key: str, where: str) -> str | None:
    return _str(m[key], f"{where}.{key}") if m.get(key) is not None else None


def parse(raw: Any) -> Config:
    root = _mapping(raw, "config", {"keycloak", "sync", "log", "targets"}, {"keycloak", "targets"})

    kc = _mapping(
        root["keycloak"],
        "keycloak",
        {"url", "realm", "client_id", "client_secret", "ca_file"},
        {"url", "realm", "client_id", "client_secret"},
    )
    keycloak = KeycloakConfig(
        url=_url(kc["url"], "keycloak.url"),
        realm=_str(kc["realm"], "keycloak.realm"),
        client_id=_str(kc["client_id"], "keycloak.client_id"),
        client_secret=_secret(kc["client_secret"], "keycloak.client_secret"),
        ca_file=_optional_str(kc, "ca_file", "keycloak"),
    )

    sync = _mapping(root.get("sync") or {}, "sync", {"interval_seconds", "dry_run"}, set())
    interval = sync.get("interval_seconds", 300)
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 1:
        raise ConfigError("sync.interval_seconds: must be a positive integer")
    dry_run = sync.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ConfigError("sync.dry_run: must be true or false")

    log = _mapping(root.get("log") or {}, "log", {"level"}, set())
    level = log.get("level", "info")
    if level not in LOG_LEVELS:
        raise ConfigError(f"log.level: must be one of {', '.join(LOG_LEVELS)}")

    raw_targets = root["targets"]
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ConfigError("targets: must be a non-empty list")
    targets = []
    names = set()
    for i, raw_t in enumerate(raw_targets):
        where = f"targets[{i}]"
        t = _mapping(
            raw_t,
            where,
            {"name", "type", "scim_url", "token", "groups", "ca_file"},
            {"name", "type", "scim_url", "token"},
        )
        name = _str(t["name"], f"{where}.name")
        if name in names:
            raise ConfigError(f"{where}.name: duplicate target name {name!r}")
        names.add(name)
        if t["type"] not in TARGET_TYPES:
            raise ConfigError(f"{where}.type: must be one of {', '.join(TARGET_TYPES)}")
        groups = None
        if t.get("groups") is not None:
            if not isinstance(t["groups"], list) or not t["groups"]:
                raise ConfigError(f"{where}.groups: must be a non-empty list of group paths")
            groups = []
            for j, g in enumerate(t["groups"]):
                path = _str(g, f"{where}.groups[{j}]")
                if not path.startswith("/"):
                    raise ConfigError(f"{where}.groups[{j}]: a group path starts with /")
                groups.append(path)
            groups = tuple(groups)
        targets.append(
            TargetConfig(
                name=name,
                type=t["type"],
                scim_url=_url(t["scim_url"], f"{where}.scim_url"),
                token=_secret(t["token"], f"{where}.token"),
                groups=groups,
                ca_file=_optional_str(t, "ca_file", where),
            )
        )

    return Config(
        keycloak=keycloak,
        targets=tuple(targets),
        interval_seconds=interval,
        dry_run=dry_run,
        log_level=level,
    )


def load(path: str) -> Config:
    try:
        with open(path) as f:
            raw = yaml.safe_load(f)
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"config file {path} is not valid YAML: {e}") from e
    return parse(raw)
