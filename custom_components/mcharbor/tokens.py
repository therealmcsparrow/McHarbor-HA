"""Single-use tokens for the buttons of a phone notification.

A button's action id carries one token. The token stands for one binding: which verb it may
run, on which object, in which notification, for which users, until when. It is kept in memory
only, so a restart of Home Assistant ends every button (the safe default). No Home Assistant
imports here.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Binding:
    """What one token allows. Holds no token, so it is safe to log by accident."""

    verb: str  # ACK, INSTALL, APPROVE or DENY
    entry_id: str
    object_id: str  # alert id, update entity id or approval id
    tag: str  # the notification the button belongs to
    allowed_users: frozenset[str]  # Home Assistant user ids
    expires_at: datetime
    # The notify target the button was sent to; it names the phone in the audit note.
    device: str | None = None
    # A name for the outcome text ("Approved: media"); never a secret.
    label: str = ""
    # The `mobile_app` config entry of the phone: the phone is that entry, not its name.
    phone_entry_id: str | None = None


class ActionTokens:
    """Mints and consumes tokens. A token works once, whatever the caller decides next.

    With `max_open`, minting beyond that many open tokens drops the oldest first.
    """

    def __init__(self, max_open: int | None = None) -> None:
        self._bindings: dict[str, Binding] = {}  # in the order they were minted
        self._max_open = max_open

    def __len__(self) -> int:
        return len(self._bindings)

    def __repr__(self) -> str:
        # Never the tokens, only how many there are.
        return f"ActionTokens({len(self._bindings)} open)"

    def mint(
        self,
        verb: str,
        entry_id: str,
        object_id: str,
        tag: str,
        allowed_users: frozenset[str],
        expires_at: datetime,
        *,
        device: str | None = None,
        label: str = "",
        phone_entry_id: str | None = None,
    ) -> str:
        """A new token for one button."""
        while True:
            token = secrets.token_urlsafe(16)  # 128 bits
            if token not in self._bindings:
                break
        self._bindings[token] = Binding(
            verb,
            entry_id,
            object_id,
            tag,
            frozenset(allowed_users),
            expires_at,
            device,
            label,
            phone_entry_id,
        )
        if self._max_open is not None:
            while len(self._bindings) > max(self._max_open, 1):
                del self._bindings[next(iter(self._bindings))]
        return token

    def revoke(self, tag: str) -> int:
        """Drop every token of one notification; how many were open."""
        found = [t for t, b in self._bindings.items() if b.tag == tag]
        for token in found:
            del self._bindings[token]
        return len(found)

    def consume(self, token: str, now: datetime) -> Binding | None:
        """The binding of `token`, or None if it is unknown, used or expired.

        The token is removed first, so a caller that refuses afterwards (wrong tag, wrong
        user, state changed) has still spent it.
        """
        binding, expired = self.take(token, now)
        return None if expired else binding

    def take(self, token: str, now: datetime) -> tuple[Binding | None, bool]:
        """Like `consume`, but a token that had run out is still told apart from an unknown one.

        Returns (binding, expired). The binding is None only for an unknown or used token.
        The token is spent either way.
        """
        if not isinstance(token, str):
            return None, False
        binding = self._bindings.pop(token, None)
        if binding is None:
            return None, False
        return binding, now >= binding.expires_at

    def prune(self, now: datetime) -> None:
        """Drop the tokens that have expired."""
        for token in [t for t, b in self._bindings.items() if now >= b.expires_at]:
            del self._bindings[token]
