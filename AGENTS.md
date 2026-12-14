# AGENTS.md

This repository holds implementations of the same tool in several languages
(`python/` today). What one implementation's code cannot show you:

- **`config.example.yaml` is the contract every implementation honours
  identically**: the same keys, defaults and validation (unknown keys are
  rejected), secrets only as `env:` / `file:` references re-read every run, and
  the same command line (`--config`, `--once`, `--dry-run`). Change the file and
  every implementation in the same pull request.
- **Sync behaviour is shared too**: matching on `externalId` = Keycloak user id;
  never SCIM DELETE, only `active=false`; service-account users never synced;
  a target type owns its whole reconcile (see `python/src/keycloak_scim_bridge/targets/base.py`
  for the boundary); the Keycloak user listing and scope groups are read
  completely before any target is written, so a failed listing changes nothing,
  and an unknown scope group fails the run instead of emptying the scope. A
  synced user absent from the listing is deactivated only after Keycloak
  confirms it individually (deleted, disabled, or no longer in a scope group or
  subgroup); a paged listing can miss users. That per-user check runs during
  reconcile, after creates and updates may be written, so its failure only keeps
  that user from being deactivated in that round. A disabled user's `active=false`
  goes out alone, before any other change to it.
- **`charts/keycloak-scim-bridge` is the one chart for all implementations.** It
  takes only an image and renders the config file from `values.yaml`; it must not
  learn anything language-specific. Every image must accept
  `--config <path>` as its arguments and run as a non-root user on a read-only
  root filesystem.
- **Nothing is published.** There is no released image or chart; users build the
  image from a language's `Dockerfile` and install the chart from this path.
