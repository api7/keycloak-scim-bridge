"""Integration fixtures: a real Keycloak and a real AISIX control plane.

Start them with `docker compose -f tests/compose.yaml up -d`. The URLs and the AISIX bootstrap
administrator are read from the environment; the defaults match compose.yaml.
"""

from __future__ import annotations

import os
import time
import uuid

import httpx
import pytest

from keycloak_scim_bridge import keycloak
from keycloak_scim_bridge.config import parse

KEYCLOAK_URL = os.environ.get("KCSB_IT_KEYCLOAK_URL", "http://localhost:18081")
KEYCLOAK_ADMIN = os.environ.get("KCSB_IT_KEYCLOAK_ADMIN", "admin")
KEYCLOAK_ADMIN_PASSWORD = os.environ.get("KCSB_IT_KEYCLOAK_ADMIN_PASSWORD", "admin")
AISIX_URL = os.environ.get("KCSB_IT_AISIX_URL", "http://localhost:18080")
AISIX_ADMIN_EMAIL = os.environ.get("KCSB_IT_AISIX_ADMIN_EMAIL", "admin@example.com")
AISIX_BOOTSTRAP_PASSWORD = os.environ.get("KCSB_IT_AISIX_ADMIN_PASSWORD", "Bootstrap-Pass-123")
AISIX_CHANGED_PASSWORD = AISIX_BOOTSTRAP_PASSWORD + "-changed"


def _wait(url: str, timeout: float = 240) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if httpx.get(url, timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            pytest.fail(f"{url} did not become ready; is tests/compose.yaml running?")
        time.sleep(2)


class Aisix:
    """Test-side access to AISIX: the console API for setup and SCIM for assertions."""

    def __init__(self, base: str, token: str):
        self.base = base
        self.scim_url = f"{base}/scim/v2"
        self.token = token
        self.http = httpx.Client(
            base_url=self.scim_url, headers={"Authorization": f"Bearer {token}"}, timeout=30
        )

    def users(self) -> list[dict]:
        resp = self.http.get("/Users", params={"startIndex": 1, "count": 200})
        resp.raise_for_status()
        body = resp.json()
        assert body["totalResults"] <= 200, "test org grew past one page"
        return body.get("Resources") or []

    def by_external_id(self, external_id: str) -> dict | None:
        found = [u for u in self.users() if u.get("externalId") == external_id]
        return found[0] if found else None

    def delete_synced(self) -> None:
        # Test isolation only; the bridge itself never deletes.
        for u in self.users():
            if u.get("externalId"):
                self.http.delete(f"/Users/{u['id']}").raise_for_status()


def _aisix_token() -> str:
    _wait(f"{AISIX_URL}/healthz")
    # Cookie-authenticated writes need a trusted Origin: the public base URL.
    http = httpx.Client(base_url=AISIX_URL, headers={"Origin": AISIX_URL}, timeout=30)
    resp = http.post(
        "/api/auth/sign-in/email",
        json={"email": AISIX_ADMIN_EMAIL, "password": AISIX_CHANGED_PASSWORD},
    )
    if resp.status_code != 200:
        resp = http.post(
            "/api/auth/sign-in/email",
            json={"email": AISIX_ADMIN_EMAIL, "password": AISIX_BOOTSTRAP_PASSWORD},
        )
        resp.raise_for_status()
        # The bootstrap administrator must change the password before anything else.
        http.post(
            "/api/auth/change-password",
            json={
                "currentPassword": AISIX_BOOTSTRAP_PASSWORD,
                "newPassword": AISIX_CHANGED_PASSWORD,
                "revokeOtherSessions": False,
            },
        ).raise_for_status()
    orgs = http.get("/api/orgs")
    orgs.raise_for_status()
    org = orgs.json()["data"][0]
    http.patch(f"/api/orgs/{org['id']}/settings", json={"scim_enabled": True}).raise_for_status()
    tok = http.post(
        "/api/admin_tokens",
        headers={"X-Org-Slug": org["slug"]},
        json={"name": f"it-{uuid.uuid4().hex[:8]}", "scopes": ["scim"]},
    )
    tok.raise_for_status()
    return tok.json()["plaintext"]


@pytest.fixture(scope="session")
def aisix_session() -> Aisix:
    return Aisix(AISIX_URL, _aisix_token())


@pytest.fixture
def aisix(aisix_session: Aisix) -> Aisix:
    aisix_session.delete_synced()
    return aisix_session


class Realm:
    """A throwaway Keycloak realm with a bridge client set up as the README describes."""

    def __init__(self, admin: httpx.Client, name: str):
        self.admin = admin
        self.name = name
        self.base = f"/admin/realms/{name}"
        self.client_id = "scim-bridge"
        self.client_secret = uuid.uuid4().hex

    def _ok(self, resp: httpx.Response) -> httpx.Response:
        resp.raise_for_status()
        return resp

    def setup(self) -> None:
        self._ok(self.admin.post("/admin/realms", json={"realm": self.name, "enabled": True}))
        self._ok(
            self.admin.post(
                f"{self.base}/clients",
                json={
                    "clientId": self.client_id,
                    "publicClient": False,
                    "serviceAccountsEnabled": True,
                    "standardFlowEnabled": False,
                    "directAccessGrantsEnabled": False,
                    "secret": self.client_secret,
                },
            )
        )
        client = self._ok(
            self.admin.get(f"{self.base}/clients", params={"clientId": self.client_id})
        ).json()[0]
        self.client_uuid = client["id"]
        sa = self._ok(self.admin.get(f"{self.base}/clients/{client['id']}/service-account-user"))
        self.service_account_id = sa.json()["id"]
        rm = self._ok(
            self.admin.get(f"{self.base}/clients", params={"clientId": "realm-management"})
        ).json()[0]
        role = self._ok(self.admin.get(f"{self.base}/clients/{rm['id']}/roles/view-users")).json()
        self._ok(
            self.admin.post(
                f"{self.base}/users/{self.service_account_id}/role-mappings/clients/{rm['id']}",
                json=[role],
            )
        )
        scopes = self._ok(self.admin.get(f"{self.base}/client-scopes")).json()
        scope = next(s for s in scopes if s["name"] == "kc-admin-api")
        self._ok(
            self.admin.put(
                f"{self.base}/clients/{client['id']}/default-client-scopes/{scope['id']}"
            )
        )

    def delete(self) -> None:
        self.admin.delete(self.base)

    def update(self, **attrs) -> None:
        self._ok(self.admin.put(self.base, json=attrs))

    def create_user(self, username: str, email: str | None = "", **attrs) -> str:
        body = {"username": username, "enabled": True, **attrs}
        if email == "":
            email = f"{username}@example.com"
        if email:
            body["email"] = email
        resp = self._ok(self.admin.post(f"{self.base}/users", json=body))
        return resp.headers["Location"].rsplit("/", 1)[1]

    def update_user(self, user_id: str, **attrs) -> None:
        self._ok(self.admin.put(f"{self.base}/users/{user_id}", json=attrs))

    def delete_user(self, user_id: str) -> None:
        self._ok(self.admin.delete(f"{self.base}/users/{user_id}"))

    def create_group(self, name: str, parent: str | None = None) -> str:
        url = f"{self.base}/groups/{parent}/children" if parent else f"{self.base}/groups"
        resp = self._ok(self.admin.post(url, json={"name": name}))
        return resp.headers["Location"].rsplit("/", 1)[1]

    def join(self, user_id: str, group_id: str) -> None:
        self._ok(self.admin.put(f"{self.base}/users/{user_id}/groups/{group_id}"))

    def leave(self, user_id: str, group_id: str) -> None:
        self._ok(self.admin.delete(f"{self.base}/users/{user_id}/groups/{group_id}"))


class _AdminAuth(httpx.Auth):
    def auth_flow(self, request):
        resp = httpx.post(
            f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": KEYCLOAK_ADMIN,
                "password": KEYCLOAK_ADMIN_PASSWORD,
            },
        )
        resp.raise_for_status()
        request.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield request


@pytest.fixture(scope="session")
def keycloak_admin() -> httpx.Client:
    _wait(f"{KEYCLOAK_URL}/realms/master")
    return httpx.Client(base_url=KEYCLOAK_URL, auth=_AdminAuth(), timeout=30)


@pytest.fixture
def realm(keycloak_admin: httpx.Client):
    r = Realm(keycloak_admin, f"it-{uuid.uuid4().hex[:10]}")
    r.setup()
    yield r
    r.delete()


@pytest.fixture
def make_config(realm: Realm, aisix: Aisix, monkeypatch):
    monkeypatch.setenv("KCSB_IT_KEYCLOAK_SECRET", realm.client_secret)
    monkeypatch.setenv("KCSB_IT_AISIX_TOKEN", aisix.token)

    def build(groups: list[str] | None = None):
        target = {
            "name": "aisix",
            "type": "aisix",
            "scim_url": aisix.scim_url,
            "token": {"env": "KCSB_IT_AISIX_TOKEN"},
        }
        if groups is not None:
            target["groups"] = groups
        return parse(
            {
                "keycloak": {
                    "url": KEYCLOAK_URL,
                    "realm": realm.name,
                    "client_id": realm.client_id,
                    "client_secret": {"env": "KCSB_IT_KEYCLOAK_SECRET"},
                },
                "targets": [target],
            }
        )

    return build


@pytest.fixture
def keycloak_get_hook(monkeypatch):
    """Lets a test act on, or replace, each response the bridge reads from Keycloak.

    `hooks` receives (path, params, response) for every GET of the Admin API and
    returns the response the bridge sees. Paths are relative to the realm.
    """
    hooks = []
    real_init = keycloak.KeycloakClient.__init__

    def init(self, cfg):
        real_init(self, cfg)
        real_get = self._http.get

        def get(url, params=None, **kw):
            resp = real_get(url, params=params, **kw)
            path = str(url).removeprefix(self._admin)
            for hook in hooks:
                resp = hook(path, params or {}, resp)
            return resp

        self._http.get = get

    monkeypatch.setattr(keycloak.KeycloakClient, "__init__", init)
    return hooks
