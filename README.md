# keycloak-scim-bridge

Sync users from a Keycloak realm into SCIM 2.0 targets — today, an
[AISIX](https://docs.api7.ai/ai-gateway/) organization.

> **This repository is an example, not a supported product.** It is provided
> for customers as a starting point. If you need behaviour it does not have,
> fork it and develop it further yourself. No container image or Helm chart is
> published: you build the image from this repository and install the chart
> from its path.

## What it does

On a fixed interval the bridge reads the users of one Keycloak realm through the
Keycloak Admin REST API and reconciles each configured target against them:

| In Keycloak | In the target |
| --- | --- |
| Enabled user in scope, not yet in the target | Created (`active=true`) |
| User in scope whose attributes changed | Updated |
| User disabled | `active=false` |
| User deleted, or no longer in the target's scope | `active=false` |
| User re-enabled or back in scope | `active=true` |

- Users are matched by `externalId`, which is the Keycloak user id. The target
  user's attributes are `userName` = username, the primary email, `name.givenName`
  / `name.familyName` = first / last name, `displayName` = first and last name
  (or the username when both are empty) and `active` = enabled.
- **Nothing is ever deleted** in a target. A user who should lose access is set
  to `active=false`.
- **Scope**: by default the whole realm. A target can instead list Keycloak
  groups by path; then members of those groups and of all their subgroups are
  synced.
- Keycloak service-account users are never synced. A disabled Keycloak user who
  was never synced is not created.
- Every run is a full reconcile; nothing is stored between runs. A run with no
  changes in Keycloak writes nothing.
- The Keycloak user listing (and every scope group) is read completely before
  any target is written. If that listing fails, or a configured scope group does
  not exist, the run changes nothing.
- A synced user missing from the listing is looked up on its own before it is
  deactivated: only a user Keycloak confirms deleted, disabled or outside the
  target's groups is deactivated. One that is still enabled and in scope (a
  paged listing that shifted under concurrent changes, or a truncated one) is
  left alone for that run, with a warning. This check runs after the target's
  creates and updates, so if it fails, that one user is not deactivated in that
  run and is reported as an error; the run's other changes still apply.
- A disabled user is deactivated first, on its own, so a change to its other
  attributes that the target refuses, or a missing email, never keeps it active.

Only users are synced; Keycloak groups are not mapped to anything in the target.

### AISIX specifics

- Only users that carry an `externalId` are managed. Members created in the
  AISIX console have none and are never touched. Let this bridge be the only
  SCIM client of the organization: it treats every user with an `externalId`
  as its own.
- AISIX requires an email address. A Keycloak user without one is skipped for
  that target, with a warning.
- Email and `externalId` are unique per organization. Creating a user whose
  email is already taken (for example by a console-created member) is reported
  as a conflict and skipped.
- On AISIX Cloud (SaaS), a user whose email domain is not one of the
  organization's verified domains becomes a pending member and is sent an
  invitation email; on a self-hosted AISIX every user becomes a member at once.
  A first full sync can therefore send many invitations. Verify the domains you
  sync before the first run, and start with `--dry-run`. Invitation emails are
  capped per organization per hour; an invitation over the cap is still created
  and can be resent from the console.
- Setting `active=false` deactivates the member and disables all of their API
  keys.

## Keycloak setup

In the realm whose users you want to sync:

1. **Clients → Create client**: client type *OpenID Connect*, client ID e.g.
   `scim-bridge`. Turn on **Client authentication** and **Service accounts
   roles**; turn off *Standard flow* and *Direct access grants*.
2. **Service accounts roles → Assign role → Filter by clients**: assign
   `realm-management` **`view-users`**. (`query-users` alone is not enough.)
3. **Client scopes → Add client scope**: add **`kc-admin-api`** as a
   **Default** scope. Since Keycloak 26.8.2 the Admin REST API rejects tokens
   without this audience; without it every request fails with HTTP 401.
4. **Credentials**: copy the client secret.

## AISIX setup

In the AISIX console, as an organization owner:

1. Open **Settings → Authentication → Directory sync (SCIM)** and turn on
   **Enable SCIM provisioning**.
2. Copy the **SCIM base URL** shown there (your console URL followed by
   `/scim/v2`, e.g. `https://aisix.example.com/scim/v2`).
3. Click **Generate SCIM token** and copy the token. It is an admin token that
   can only call the SCIM endpoints; manage or revoke it on the admin tokens
   page.

## Configuration

The bridge reads one YAML file. [`config.example.yaml`](config.example.yaml)
documents every key; the important ones:

| Key | Required | Default | Meaning |
| --- | --- | --- | --- |
| `keycloak.url` | yes | | Keycloak base URL |
| `keycloak.realm` | yes | | Realm to sync |
| `keycloak.client_id` | yes | | The client from *Keycloak setup* |
| `keycloak.client_secret` | yes | | Secret reference (see below) |
| `keycloak.ca_file` | no | system CAs | PEM bundle for Keycloak's TLS |
| `sync.interval_seconds` | no | `300` | Pause between runs; the first run starts at once |
| `sync.dry_run` | no | `false` | Log every planned change, write nothing |
| `log.level` | no | `info` | `debug`, `info`, `warning` or `error` |
| `targets[].name` | yes | | Unique name, used in logs |
| `targets[].type` | yes | | `aisix` |
| `targets[].scim_url` | yes | | SCIM base URL |
| `targets[].token` | yes | | Secret reference to the SCIM bearer token |
| `targets[].groups` | no | whole realm | Keycloak group paths, e.g. `/engineering` |
| `targets[].ca_file` | no | system CAs | PEM bundle for the target's TLS |

Secrets never appear in the file. A secret is a reference with exactly one of:

```yaml
client_secret:
  env: KEYCLOAK_CLIENT_SECRET   # read from this environment variable
# or
client_secret:
  file: /run/secrets/keycloak   # read from this file
```

Secrets are re-read on every run, so a rotated secret file takes effect without
a restart. Unknown keys are rejected.

Command line:

```
keycloak-scim-bridge --config config.yaml [--once] [--dry-run]
```

`--once` runs one sync and exits (exit code 1 if anything failed, 2 for an
invalid config); `--dry-run` forces dry-run on.

## Build the image

The Python implementation lives in [`python/`](python/):

```sh
docker build -t registry.example.com/keycloak-scim-bridge:0.1.0 python
docker push registry.example.com/keycloak-scim-bridge:0.1.0
```

## Run with Docker

```sh
docker run --rm \
  -v "$PWD/config.yaml:/etc/keycloak-scim-bridge/config.yaml:ro" \
  -e KEYCLOAK_CLIENT_SECRET=... \
  -e AISIX_SCIM_TOKEN=... \
  registry.example.com/keycloak-scim-bridge:0.1.0 --dry-run
```

The image reads `/etc/keycloak-scim-bridge/config.yaml` by default; add
`--once` to run a single sync. Start with `--dry-run` and check the log before
letting it write.

## Install with Helm

The chart in [`charts/keycloak-scim-bridge`](charts/keycloak-scim-bridge) runs
the bridge as a single-replica Deployment. It renders the config file from
`values.yaml` into a ConfigMap; secrets stay in Kubernetes Secrets and are
mounted as files the config file refers to.

```sh
kubectl create namespace scim-bridge
kubectl -n scim-bridge create secret generic keycloak-scim-bridge \
  --from-literal=client-secret=...
kubectl -n scim-bridge create secret generic aisix-scim-token \
  --from-literal=token=...

cat > values.yaml <<'EOF'
image:
  repository: registry.example.com/keycloak-scim-bridge
  tag: 0.1.0
keycloak:
  url: https://keycloak.example.com
  realm: example
  clientId: scim-bridge
  clientSecret:
    existingSecret: keycloak-scim-bridge
targets:
  - name: aisix
    type: aisix
    scimUrl: https://aisix.example.com/scim/v2
    token:
      existingSecret: aisix-scim-token
    groups:
      - /engineering
sync:
  dryRun: true
EOF

helm install scim-bridge ./charts/keycloak-scim-bridge -n scim-bridge -f values.yaml
kubectl -n scim-bridge logs deploy/scim-bridge-keycloak-scim-bridge -f
```

`image.repository` and `image.tag` are required: the chart has no default
image. See the chart's [`values.yaml`](charts/keycloak-scim-bridge/values.yaml)
for every value, including CA bundles from Secrets.

## Development

```sh
cd python
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/ruff format --check .
docker compose -f tests/compose.yaml up -d   # Keycloak + AISIX + Postgres
.venv/bin/pytest -v tests
docker compose -f tests/compose.yaml down -v
```

The integration tests create a throwaway realm per test and talk to the real
Keycloak and AISIX started by `tests/compose.yaml`.

## License

[Apache-2.0](LICENSE)
