"""Target type `aisix`: the SCIM 2.0 Users endpoint of an AISIX organization."""

from __future__ import annotations

import contextlib
import logging

import httpx

from ..config import TargetConfig
from ..keycloak import KeycloakUser
from .base import DesiredUser, Report, Target

log = logging.getLogger(__name__)

USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
PAGE_SIZE = 200  # AISIX's maximum `count`


class _Skip(Exception):
    """AISIX refused a write for a reason a retry cannot fix."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class AisixTarget(Target):
    def __init__(self, cfg: TargetConfig):
        super().__init__(cfg.name)
        token = cfg.token.resolve(f"target {cfg.name}: token")
        self._http = httpx.Client(
            base_url=cfg.scim_url,
            timeout=30.0,
            verify=cfg.ca_file if cfg.ca_file else True,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/scim+json",
            },
        )

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, **kw) -> dict:
        resp = self._http.request(method, path, **kw)
        if resp.status_code in (200, 201):
            return resp.json()
        detail = resp.text[:300]
        scim_type = None
        with contextlib.suppress(ValueError):
            scim_type = resp.json().get("scimType")
        if resp.status_code == 409:
            raise _Skip("conflict", f"HTTP 409 {scim_type or ''}: {detail}")
        if resp.status_code == 403 and scim_type == "mutability":
            raise _Skip("skip", f"HTTP 403 mutability: {detail}")
        raise RuntimeError(f"{method} {path}: HTTP {resp.status_code} {detail}")

    def _list_users(self) -> list[dict]:
        users: list[dict] = []
        start = 1
        while True:
            page = self._request("GET", "/Users", params={"startIndex": start, "count": PAGE_SIZE})
            resources = page.get("Resources") or []
            users.extend(resources)
            start += len(resources)
            if not resources or start > int(page.get("totalResults", 0)):
                return users

    def reconcile(self, in_scope: list[KeycloakUser], dry_run: bool) -> Report:
        report = Report(target=self.name, dry_run=dry_run)
        # Only users carrying an externalId came from a directory sync. Members
        # created in the AISIX console have none and are never touched.
        managed = {u["externalId"]: u for u in self._list_users() if u.get("externalId")}
        prefix = "[dry-run] would " if dry_run else ""

        handled: set[str] = set()
        for kc_user in in_scope:
            desired = DesiredUser.from_keycloak(kc_user)
            handled.add(desired.external_id)
            label = f"{desired.user_name} (externalId={desired.external_id})"
            if not desired.email:
                log.warning("target=%s skip %s: Keycloak user has no email", self.name, label)
                report.skipped.append(label)
                continue
            current = managed.get(desired.external_id)
            try:
                if current is None:
                    if not desired.active:
                        continue
                    log.info("target=%s %screate user %s", self.name, prefix, label)
                    if not dry_run:
                        self._request("POST", "/Users", json=_resource(desired))
                    report.created.append(label)
                    continue
                ops = _diff(current, desired)
                if not ops:
                    continue
                was_active = bool(current.get("active", True))
                if desired.active and not was_active:
                    bucket, verb = report.reactivated, "reactivate"
                elif not desired.active and was_active:
                    bucket, verb = report.deactivated, "deactivate"
                else:
                    bucket, verb = report.updated, "update"
                changed = ", ".join(op["path"] for op in ops)
                log.info("target=%s %s%s user %s: %s", self.name, prefix, verb, label, changed)
                if not dry_run:
                    self._patch(current["id"], ops)
                bucket.append(label)
            except _Skip as e:
                self._record_skip(report, label, e)
            except (RuntimeError, httpx.HTTPError) as e:
                log.error("target=%s %s: %s", self.name, label, e)
                report.errors.append(label)

        for external_id, current in managed.items():
            if external_id in handled or not current.get("active", True):
                continue
            label = f"{current.get('userName')} (externalId={external_id})"
            log.info(
                "target=%s %sdeactivate user %s: not in scope or deleted in Keycloak",
                self.name,
                prefix,
                label,
            )
            try:
                if not dry_run:
                    self._patch(
                        current["id"], [{"op": "replace", "path": "active", "value": False}]
                    )
                report.deactivated.append(label)
            except _Skip as e:
                self._record_skip(report, label, e)
            except (RuntimeError, httpx.HTTPError) as e:
                log.error("target=%s %s: %s", self.name, label, e)
                report.errors.append(label)
        return report

    def _record_skip(self, report: Report, label: str, e: _Skip) -> None:
        log.warning("target=%s skip %s: %s", self.name, label, e)
        (report.conflicts if e.kind == "conflict" else report.skipped).append(label)

    def _patch(self, user_id: str, ops: list[dict]) -> None:
        self._request(
            "PATCH",
            f"/Users/{user_id}",
            json={"schemas": [PATCH_SCHEMA], "Operations": ops},
        )


def _resource(d: DesiredUser) -> dict:
    res = {
        "schemas": [USER_SCHEMA],
        "externalId": d.external_id,
        "userName": d.user_name,
        "displayName": d.display_name,
        "emails": [{"value": d.email, "primary": True}],
        "active": d.active,
    }
    name = {k: v for k, v in (("givenName", d.given_name), ("familyName", d.family_name)) if v}
    if name:
        res["name"] = name
    return res


def _primary_email(resource: dict) -> str | None:
    emails = resource.get("emails") or []
    for e in emails:
        if e.get("primary"):
            return e.get("value")
    return emails[0].get("value") if emails else None


def _diff(current: dict, d: DesiredUser) -> list[dict]:
    ops: list[dict] = []

    def replace(path: str, value) -> None:
        ops.append({"op": "replace", "path": path, "value": value})

    if current.get("userName") != d.user_name:
        replace("userName", d.user_name)
    if (_primary_email(current) or "").casefold() != (d.email or "").casefold():
        replace("emails", [{"value": d.email, "primary": True}])
    name = current.get("name") or {}
    for attr, want in (("givenName", d.given_name), ("familyName", d.family_name)):
        have = name.get(attr) or None
        if have != want:
            # AISIX 1.13.0 and earlier reject `remove` on name.* (they require a
            # string value), so a name part Keycloak no longer has is cleared with
            # an empty string, which every version accepts.
            replace(f"name.{attr}", want or "")
    if current.get("displayName") != d.display_name:
        replace("displayName", d.display_name)
    if bool(current.get("active", True)) != d.active:
        replace("active", d.active)
    return ops
