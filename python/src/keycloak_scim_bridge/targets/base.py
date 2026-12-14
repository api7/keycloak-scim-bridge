"""The boundary every target type implements.

A target type owns the whole reconcile against its provider, because providers
differ in exactly the places a reconcile depends on: whether users can be listed
without a filter, which filters work, whether Groups exist, and which errors mean
"leave this user alone". The shared pieces (the desired SCIM shape of a Keycloak
user and the change report) live here.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field

from ..keycloak import KeycloakUser

log = logging.getLogger(__name__)


ConfirmAbsent = Callable[[str], str | None]
"""Asks Keycloak about one user missing from `in_scope`, by Keycloak user id.

Returns why the user must be deactivated (deleted, disabled, out of scope), or
None when Keycloak shows the user still enabled and in scope: the listing missed
it, so it is left alone this round. Raises when Keycloak cannot be read.
"""


@dataclass(frozen=True)
class DesiredUser:
    """The SCIM attributes a Keycloak user maps to."""

    external_id: str
    user_name: str
    email: str | None
    given_name: str | None
    family_name: str | None
    display_name: str
    active: bool

    @classmethod
    def from_keycloak(cls, u: KeycloakUser) -> DesiredUser:
        full = " ".join(p for p in (u.first_name, u.last_name) if p)
        return cls(
            external_id=u.id,
            user_name=u.username,
            email=u.email,
            given_name=u.first_name,
            family_name=u.last_name,
            display_name=full or u.username,
            active=u.enabled,
        )


@dataclass
class Report:
    """What one reconcile of one target did (or, in dry-run, would do)."""

    target: str
    dry_run: bool
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)
    reactivated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def writes(self) -> int:
        return len(self.created) + len(self.updated) + len(self.deactivated) + len(self.reactivated)

    def summary(self) -> str:
        return (
            f"target={self.target} dry_run={str(self.dry_run).lower()} "
            f"created={len(self.created)} updated={len(self.updated)} "
            f"deactivated={len(self.deactivated)} reactivated={len(self.reactivated)} "
            f"skipped={len(self.skipped)} conflicts={len(self.conflicts)} "
            f"errors={len(self.errors)}"
        )


class Target(ABC):
    def __init__(self, name: str):
        self.name = name

    @abstractmethod
    def reconcile(
        self, in_scope: list[KeycloakUser], dry_run: bool, confirm_absent: ConfirmAbsent
    ) -> Report:
        """Make the target match `in_scope`.

        Every user the target got from this bridge and that is not in `in_scope`
        ends inactive once `confirm_absent` gives a reason; a disabled user in
        scope ends inactive even when nothing else about it can be written;
        nobody is ever deleted.
        """

    def close(self) -> None:  # noqa: B027 - optional hook
        pass
