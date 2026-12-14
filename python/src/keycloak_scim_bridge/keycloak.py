"""Reads users from the Keycloak Admin REST API with a client-credentials service account."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from .config import KeycloakConfig

log = logging.getLogger(__name__)

PAGE_SIZE = 100


class KeycloakError(Exception):
    pass


@dataclass(frozen=True)
class KeycloakUser:
    id: str
    username: str
    email: str | None
    first_name: str | None
    last_name: str | None
    enabled: bool


def _user(rep: dict) -> KeycloakUser:
    return KeycloakUser(
        id=rep["id"],
        username=rep["username"],
        email=rep.get("email") or None,
        first_name=rep.get("firstName") or None,
        last_name=rep.get("lastName") or None,
        enabled=bool(rep.get("enabled", False)),
    )


class KeycloakClient:
    def __init__(self, cfg: KeycloakConfig):
        self._cfg = cfg
        self._secret = cfg.client_secret.resolve("keycloak.client_secret")
        self._http = httpx.Client(
            base_url=cfg.url, timeout=30.0, verify=cfg.ca_file if cfg.ca_file else True
        )
        self._token: str | None = None
        self._token_expires = 0.0
        self._admin = f"/admin/realms/{quote(cfg.realm, safe='')}"

    def close(self) -> None:
        self._http.close()

    def _access_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires:
            return self._token
        realm = quote(self._cfg.realm, safe="")
        resp = self._http.post(
            f"/realms/{realm}/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._cfg.client_id,
                "client_secret": self._secret,
            },
        )
        if resp.status_code != 200:
            raise KeycloakError(f"token request failed: HTTP {resp.status_code} {resp.text[:300]}")
        body = resp.json()
        self._token = body["access_token"]
        self._token_expires = time.monotonic() + max(int(body.get("expires_in", 60)) - 30, 5)
        return self._token

    def _get(self, path: str, params: dict | None = None, missing_ok: bool = False):
        resp = self._http.get(
            self._admin + path,
            params=params,
            headers={"Authorization": f"Bearer {self._access_token()}"},
        )
        if resp.status_code == 401:
            raise KeycloakError(
                f"GET {path}: HTTP 401 — check the client secret and that the client has the "
                "kc-admin-api client scope"
            )
        if resp.status_code == 403:
            raise KeycloakError(
                f"GET {path}: HTTP 403 — the service account needs realm-management/view-users"
            )
        if resp.status_code == 404 and missing_ok:
            return None
        if resp.status_code != 200:
            raise KeycloakError(f"GET {path}: HTTP {resp.status_code} {resp.text[:300]}")
        return resp.json()

    def _paged(self, path: str, params: dict | None = None):
        first = 0
        while True:
            page = self._get(path, {**(params or {}), "first": first, "max": PAGE_SIZE})
            yield from page
            if len(page) < PAGE_SIZE:
                return
            first += PAGE_SIZE

    def realm_users(self) -> dict[str, KeycloakUser]:
        """Every user of the realm except service-account users.

        Keycloak leaves service accounts out of an unfiltered user listing and
        nowhere else: group members include them, and no representation marks
        them. This listing is therefore the only reliable way to exclude them.
        """
        return {
            u.id: u for u in map(_user, self._paged("/users", {"briefRepresentation": "false"}))
        }

    def user(self, user_id: str) -> KeycloakUser | None:
        """The user with this id, or None if it does not exist."""
        rep = self._get(f"/users/{quote(user_id, safe='')}", missing_ok=True)
        return None if rep is None else _user(rep)

    def user_group_paths(self, user_id: str) -> list[str]:
        """Paths of the groups the user is a direct member of."""
        return [
            g["path"]
            for g in self._paged(
                f"/users/{quote(user_id, safe='')}/groups", {"briefRepresentation": "true"}
            )
        ]

    def group_member_ids(self, paths: tuple[str, ...]) -> set[str]:
        """Ids of the members of the groups at `paths` and of all their subgroups."""
        ids: set[str] = set()
        seen: set[str] = set()
        pending = [self._group_by_path(p) for p in paths]
        while pending:
            group_id = pending.pop()
            if group_id in seen:
                continue
            seen.add(group_id)
            ids.update(
                m["id"]
                for m in self._paged(f"/groups/{group_id}/members", {"briefRepresentation": "true"})
            )
            pending.extend(child["id"] for child in self._paged(f"/groups/{group_id}/children"))
        return ids

    def _group_by_path(self, path: str) -> str:
        encoded = "/".join(quote(segment, safe="") for segment in path.strip("/").split("/"))
        resp = self._http.get(
            f"{self._admin}/group-by-path/{encoded}",
            headers={"Authorization": f"Bearer {self._access_token()}"},
        )
        if resp.status_code == 404:
            # Fail the run rather than treat the group as empty: an empty scope
            # would deactivate every user the target got from this group.
            raise KeycloakError(f"group {path!r} does not exist in realm {self._cfg.realm!r}")
        if resp.status_code != 200:
            raise KeycloakError(f"group lookup {path!r}: HTTP {resp.status_code} {resp.text[:300]}")
        return resp.json()["id"]
