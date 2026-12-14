"""End-to-end sync from a real Keycloak realm into a real AISIX organization."""

from __future__ import annotations

import subprocess
import sys

import httpx
import yaml

from keycloak_scim_bridge import keycloak
from keycloak_scim_bridge.sync import run_once
from keycloak_scim_bridge.targets import aisix as aisix_target


def sync(cfg, dry_run=False):
    result = run_once(cfg, dry_run=dry_run)
    assert not result.failed, result.failed
    assert len(result.reports) == 1
    return result.reports[0]


def test_creates_user_with_mapped_attributes(realm, aisix, make_config):
    uid = realm.create_user("alice", firstName="Alice", lastName="Liddell")

    report = sync(make_config())

    assert len(report.created) == 1
    u = aisix.by_external_id(uid)
    assert u["userName"] == "alice"
    assert u["emails"][0]["value"] == "alice@example.com"
    assert u["name"] == {"givenName": "Alice", "familyName": "Liddell"}
    assert u["displayName"] == "Alice Liddell"
    assert u["active"] is True


def test_updates_changed_attributes(realm, aisix, make_config):
    cfg = make_config()
    uid = realm.create_user("bob", firstName="Bob", lastName="Builder")
    sync(cfg)

    realm.update_user(uid, email="robert@example.com", firstName="Robert", lastName="")
    report = sync(cfg)

    assert len(report.updated) == 1
    u = aisix.by_external_id(uid)
    assert u["emails"][0]["value"] == "robert@example.com"
    assert u["name"] == {"givenName": "Robert"}
    assert u["displayName"] == "Robert"
    assert u["active"] is True


def test_disabled_user_becomes_inactive_and_returns_when_enabled(realm, aisix, make_config):
    cfg = make_config()
    uid = realm.create_user("carol")
    sync(cfg)

    realm.update_user(uid, enabled=False)
    report = sync(cfg)
    assert len(report.deactivated) == 1
    assert aisix.by_external_id(uid)["active"] is False

    realm.update_user(uid, enabled=True)
    report = sync(cfg)
    assert len(report.reactivated) == 1
    assert aisix.by_external_id(uid)["active"] is True


def test_disabled_user_is_not_created(realm, aisix, make_config):
    uid = realm.create_user("dormant", enabled=False)

    report = sync(make_config())

    assert report.writes == 0
    assert aisix.by_external_id(uid) is None


def test_user_deleted_in_keycloak_becomes_inactive(realm, aisix, make_config):
    cfg = make_config()
    uid = realm.create_user("dave")
    sync(cfg)

    realm.delete_user(uid)
    report = sync(cfg)

    assert len(report.deactivated) == 1
    u = aisix.by_external_id(uid)
    assert u is not None, "the bridge must never delete"
    assert u["active"] is False


def test_leaving_scope_group_deactivates_and_rejoining_reactivates(realm, aisix, make_config):
    eng = realm.create_group("eng")
    inside = realm.create_user("erin")
    outside = realm.create_user("frank")
    realm.join(inside, eng)
    cfg = make_config(groups=["/eng"])

    sync(cfg)
    assert aisix.by_external_id(inside)["active"] is True
    assert aisix.by_external_id(outside) is None

    realm.leave(inside, eng)
    report = sync(cfg)
    assert len(report.deactivated) == 1
    assert aisix.by_external_id(inside)["active"] is False

    realm.join(inside, eng)
    sync(cfg)
    assert aisix.by_external_id(inside)["active"] is True


def test_subgroup_members_are_in_scope(realm, aisix, make_config, monkeypatch):
    # A page smaller than the subgroup count pins paging of children and members.
    monkeypatch.setattr(keycloak, "PAGE_SIZE", 2)
    eng = realm.create_group("eng")
    subgroups = [realm.create_group(f"team-{i}", parent=eng) for i in range(5)]
    deep = realm.create_group("deep", parent=subgroups[-1])
    members = [realm.create_user(f"member-{i}") for i in range(3)]
    realm.join(members[0], subgroups[-1])
    realm.join(members[1], deep)
    realm.join(members[2], subgroups[0])

    sync(make_config(groups=["/eng"]))

    for uid in members:
        assert aisix.by_external_id(uid)["active"] is True


def test_realm_scope_pages_through_all_users(realm, aisix, make_config, monkeypatch):
    monkeypatch.setattr(keycloak, "PAGE_SIZE", 2)
    monkeypatch.setattr(aisix_target, "PAGE_SIZE", 2)
    uids = [realm.create_user(f"user-{i}") for i in range(5)]
    cfg = make_config()

    sync(cfg)
    for uid in uids:
        assert aisix.by_external_id(uid)["active"] is True
    # Every synced user is on some page of the target listing, so nothing is re-created.
    assert sync(cfg).writes == 0


def test_service_accounts_are_never_synced(realm, aisix, make_config):
    eng = realm.create_group("eng")
    realm.update_user(realm.service_account_id, email="robot@example.com")
    realm.join(realm.service_account_id, eng)

    for groups in (None, ["/eng"]):
        report = sync(make_config(groups=groups))
        assert report.writes == 0
    assert aisix.by_external_id(realm.service_account_id) is None


def test_user_without_email_is_skipped(realm, aisix, make_config):
    no_email = realm.create_user("ghost", email=None)
    with_email = realm.create_user("henry")

    report = sync(make_config())

    assert [s for s in report.skipped if no_email in s]
    assert aisix.by_external_id(no_email) is None
    assert aisix.by_external_id(with_email)["active"] is True


def test_email_taken_by_console_member_is_a_conflict(realm, aisix, make_config):
    console = [u for u in aisix.users() if not u.get("externalId")]
    assert console, "the bootstrap administrator is a console-created member"
    admin = console[0]
    # A Keycloak user claiming the console member's email: AISIX answers 409.
    clash = realm.create_user("impostor", email=admin["emails"][0]["value"])

    report = sync(make_config())

    assert [c for c in report.conflicts if clash in c]
    assert not report.errors
    assert not report.skipped
    after = {u["id"]: u for u in aisix.users()}
    for member in console:
        assert after[member["id"]] == member


def test_disabled_user_without_email_becomes_inactive(realm, aisix, make_config):
    cfg = make_config()
    uid = realm.create_user("quinn")
    sync(cfg)

    realm.update_user(uid, email="", enabled=False)
    report = sync(cfg)

    assert [d for d in report.deactivated if uid in d]
    assert aisix.by_external_id(uid)["active"] is False


def test_disabled_user_becomes_inactive_when_its_other_changes_conflict(
    realm, aisix, make_config, monkeypatch
):
    # AISIX answers 409 to an attribute change that collides with another SCIM
    # user, e.g. a pending member's email on AISIX Cloud. The compose stack runs
    # self-hosted, where no such collision exists, so the answer is injected.
    real_init = aisix_target.AisixTarget.__init__

    def init(self, cfg):
        real_init(self, cfg)
        real_request = self._http.request

        def request(method, url, **kw):
            ops = (kw.get("json") or {}).get("Operations") or []
            if method == "PATCH" and any(op["path"] != "active" for op in ops):
                return httpx.Response(
                    409,
                    json={"scimType": "uniqueness", "detail": "taken"},
                    request=httpx.Request(method, url),
                )
            return real_request(method, url, **kw)

        self._http.request = request

    cfg = make_config()
    uid = realm.create_user("rita")
    sync(cfg)
    monkeypatch.setattr(aisix_target.AisixTarget, "__init__", init)

    realm.update_user(uid, email="rita.new@example.com", enabled=False)
    report = sync(cfg)

    assert [d for d in report.deactivated if uid in d]
    assert [c for c in report.conflicts if uid in c]
    assert aisix.by_external_id(uid)["active"] is False


def test_user_name_change_keeps_the_member_email(realm, aisix, make_config):
    cfg = make_config()
    uid = realm.create_user("sam")
    sync(cfg)

    # AISIX reads a userName shaped like an email address as the member's email.
    realm.update(editUsernameAllowed=True)
    realm.update_user(uid, username="sam.renamed@example.org")
    report = sync(cfg)

    assert len(report.updated) == 1
    u = aisix.by_external_id(uid)
    assert u["userName"] == "sam.renamed@example.org"
    assert u["emails"][0]["value"] == "sam@example.com"
    # The email filter matches the address AISIX holds the member under.
    resp = aisix.http.get("/Users", params={"filter": 'emails.value eq "sam@example.com"'})
    resp.raise_for_status()
    assert [r["id"] for r in resp.json().get("Resources") or []] == [u["id"]]


def _after_first_page(path: str, action):
    done = []

    def hook(seen: str, params: dict, resp):
        if seen == path and params.get("first") == 0 and not done:
            done.append(True)
            action()
        return resp

    return hook


def test_user_missed_by_a_shifting_listing_is_not_deactivated(
    realm, aisix, make_config, monkeypatch, keycloak_get_hook
):
    monkeypatch.setattr(keycloak, "PAGE_SIZE", 2)
    uids = [realm.create_user(f"user-{i}") for i in range(7)]
    cfg = make_config()
    sync(cfg)

    # Deleting user-0 once the first page is read shifts user-2 out of the listing.
    keycloak_get_hook.append(_after_first_page("/users", lambda: realm.delete_user(uids[0])))
    report = sync(cfg)

    assert aisix.by_external_id(uids[2])["active"] is True
    assert [s for s in report.skipped if uids[2] in s]
    keycloak_get_hook.clear()
    report = sync(cfg)
    assert [d for d in report.deactivated if uids[0] in d]
    assert aisix.by_external_id(uids[0])["active"] is False

    # A missed user that is disabled is deactivated.
    def delete_and_disable():
        realm.delete_user(uids[1])
        realm.update_user(uids[3], enabled=False)

    keycloak_get_hook.append(_after_first_page("/users", delete_and_disable))
    report = sync(cfg)

    assert aisix.by_external_id(uids[3])["active"] is False
    assert [d for d in report.deactivated if uids[3] in d]


def test_member_missed_by_a_shifting_group_listing_is_not_deactivated(
    realm, aisix, make_config, monkeypatch, keycloak_get_hook
):
    monkeypatch.setattr(keycloak, "PAGE_SIZE", 2)
    eng = realm.create_group("eng")
    team = realm.create_group("team", parent=eng)
    uids = [realm.create_user(f"member-{i}") for i in range(5)]
    for uid in uids:
        realm.join(uid, team)
    cfg = make_config(groups=["/eng"])
    sync(cfg)

    # member-0 leaves once the first page is read, which shifts member-2 out of
    # the listing; member-2 is still in scope through the subgroup /eng/team.
    keycloak_get_hook.append(
        _after_first_page(f"/groups/{team}/members", lambda: realm.leave(uids[0], team))
    )
    report = sync(cfg)

    assert aisix.by_external_id(uids[2])["active"] is True
    assert [s for s in report.skipped if uids[2] in s]
    # member-0 was on the page already read; the next run confirms it left.
    keycloak_get_hook.clear()
    report = sync(cfg)
    assert [d for d in report.deactivated if uids[0] in d]
    assert aisix.by_external_id(uids[0])["active"] is False
    assert aisix.by_external_id(uids[2])["active"] is True


def test_keycloak_error_on_a_later_page_writes_nothing(
    realm, aisix, make_config, monkeypatch, keycloak_get_hook
):
    monkeypatch.setattr(keycloak, "PAGE_SIZE", 2)
    uids = [realm.create_user(f"user-{i}") for i in range(5)]
    cfg = make_config()
    sync(cfg)
    realm.delete_user(uids[4])
    realm.create_user("user-new")
    before = aisix.users()

    def fail_later_pages(path, params, resp):
        if path == "/users" and params.get("first", 0) > 0:
            return httpx.Response(503, text="unavailable", request=resp.request)
        return resp

    keycloak_get_hook.append(fail_later_pages)
    result = run_once(cfg)

    assert result.failed == ["keycloak"]
    assert aisix.users() == before


def test_dry_run_writes_nothing(realm, aisix, make_config):
    cfg = make_config()
    leaving = realm.create_user("ivan")
    staying = realm.create_user("judy")
    sync(cfg)
    realm.delete_user(leaving)
    realm.update_user(staying, firstName="Judith")
    new = realm.create_user("kim")
    before = aisix.users()

    report = sync(cfg, dry_run=True)

    assert report.dry_run
    assert len(report.created) == 1 and new in report.created[0]
    assert len(report.updated) == 1 and staying in report.updated[0]
    assert len(report.deactivated) == 1 and leaving in report.deactivated[0]
    assert aisix.users() == before


def test_second_run_writes_nothing(realm, aisix, make_config):
    eng = realm.create_group("eng")
    for name in ("leo", "mia"):
        realm.join(realm.create_user(name, firstName=name.title()), eng)
    realm.create_user("nobody-first-name")
    disabled = realm.create_user("ned")
    cfg = make_config()
    sync(cfg)
    realm.update_user(disabled, enabled=False)
    sync(cfg)
    before = aisix.users()

    report = sync(cfg)

    assert report.writes == 0, report.summary()
    assert aisix.users() == before


def test_cli_once_dry_run(realm, aisix, make_config, tmp_path):
    uid = realm.create_user("olga")
    cfg = make_config()
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "keycloak": {
                    "url": cfg.keycloak.url,
                    "realm": cfg.keycloak.realm,
                    "client_id": cfg.keycloak.client_id,
                    "client_secret": {"env": "KCSB_IT_KEYCLOAK_SECRET"},
                },
                "targets": [
                    {
                        "name": "aisix",
                        "type": "aisix",
                        "scim_url": aisix.scim_url,
                        "token": {"env": "KCSB_IT_AISIX_TOKEN"},
                    }
                ],
            }
        )
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "keycloak_scim_bridge",
            "--config",
            str(path),
            "--once",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert proc.returncode == 0, proc.stderr
    assert f"[dry-run] would create user olga (externalId={uid})" in proc.stderr
    assert aisix.by_external_id(uid) is None


def test_unknown_scope_group_fails_without_writing(realm, aisix, make_config):
    uid = realm.create_user("pat")
    sync(make_config())

    result = run_once(make_config(groups=["/does-not-exist"]))

    assert result.failed == ["keycloak"]
    assert aisix.by_external_id(uid)["active"] is True
