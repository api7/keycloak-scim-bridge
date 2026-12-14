"""Command line entry point."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

from . import sync
from .config import ConfigError, load

log = logging.getLogger("keycloak_scim_bridge")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="keycloak-scim-bridge",
        description="Sync Keycloak users into SCIM 2.0 targets.",
    )
    parser.add_argument(
        "--config", default="config.yaml", help="config file (default: %(default)s)"
    )
    parser.add_argument("--once", action="store_true", help="run one sync and exit")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="log every planned change and write nothing (overrides sync.dry_run)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr, level=logging.INFO
    )
    try:
        cfg = load(args.config)
    except ConfigError as e:
        log.error("%s", e)
        return 2
    logging.getLogger().setLevel(cfg.log_level.upper())
    # httpx logs every request at INFO, which would bury the change log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    dry_run = True if args.dry_run else None

    if args.once:
        return 0 if sync.run_once(cfg, dry_run).ok else 1

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("starting: syncing every %ss", cfg.interval_seconds)
    while not stop.is_set():
        try:
            sync.run_once(cfg, dry_run)
        except Exception:
            log.exception("sync run failed")
        stop.wait(cfg.interval_seconds)
    log.info("stopped")
    return 0
