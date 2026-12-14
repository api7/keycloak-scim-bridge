"""One full reconcile of every configured target against Keycloak."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from . import targets
from .config import Config
from .keycloak import KeycloakClient, KeycloakError, KeycloakUser
from .targets.base import ConfirmAbsent

log = logging.getLogger(__name__)


@dataclass
class RunResult:
    reports: list[targets.Report] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed and not any(r.errors for r in self.reports)


def _in_groups(path: str, scope: tuple[str, ...]) -> bool:
    for g in scope:
        root = "/" + g.strip("/")
        if path == root or path.startswith(root + "/"):
            return True
    return False


def _confirm_absent(
    kc: KeycloakClient, target: str, scope: tuple[str, ...] | None
) -> ConfirmAbsent:
    # A paged listing can miss a user: a deletion or group removal during the
    # read shifts later pages, and a directory behind Keycloak may truncate its
    # answer. Deactivating also disables the user's credentials in the target,
    # so absence from the listing alone is never enough.
    def confirm(user_id: str) -> str | None:
        user = kc.user(user_id)
        if user is None:
            return "deleted in Keycloak"
        if not user.enabled:
            return "disabled in Keycloak"
        if scope is not None and not any(
            _in_groups(p, scope) for p in kc.user_group_paths(user_id)
        ):
            return "no longer in the target's scope"
        log.warning(
            "target=%s user %s (id=%s) is enabled and in scope in Keycloak but was missing "
            "from the listing; left alone this run",
            target,
            user.username,
            user_id,
        )
        return None

    return confirm


def run_once(cfg: Config, dry_run: bool | None = None) -> RunResult:
    dry_run = cfg.dry_run if dry_run is None else dry_run
    result = RunResult()
    kc = KeycloakClient(cfg.keycloak)
    try:
        scopes: dict[str, list[KeycloakUser]] = {}
        # Read every scope from Keycloak before writing anywhere: a Keycloak
        # failure halfway through must not look like users leaving scope.
        try:
            realm_users = kc.realm_users()
            for t in cfg.targets:
                if t.groups is None:
                    scopes[t.name] = list(realm_users.values())
                else:
                    ids = kc.group_member_ids(t.groups)
                    # Group members not in the realm listing are service accounts.
                    scopes[t.name] = [u for i, u in realm_users.items() if i in ids]
        except KeycloakError as e:
            log.error("reading Keycloak failed, no target was changed: %s", e)
            result.failed.append("keycloak")
            return result

        for t in cfg.targets:
            try:
                target = targets.build(t)
            except Exception as e:
                log.error("target=%s cannot be set up: %s", t.name, e)
                result.failed.append(t.name)
                continue
            try:
                report = target.reconcile(
                    scopes[t.name], dry_run, _confirm_absent(kc, t.name, t.groups)
                )
            except Exception as e:
                log.error("target=%s reconcile failed: %s", t.name, e)
                result.failed.append(t.name)
                continue
            finally:
                target.close()
            log.info("sync finished: %s", report.summary())
            result.reports.append(report)
    finally:
        kc.close()
    return result
