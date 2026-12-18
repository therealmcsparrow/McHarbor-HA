"""Tests for the single-use tokens behind the buttons of a notification (tokens.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.mcharbor.tokens import ActionTokens, Binding

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)


def _mint(tokens: ActionTokens, expires_at=LATER, **extra) -> str:
    return tokens.mint(
        "APPROVE",
        "entry-1",
        "ap1",
        "mcharbor_approval_ap1",
        frozenset({"user-1"}),
        expires_at,
        **extra,
    )


def test_consume_once():
    tokens = ActionTokens()
    token = _mint(tokens, device="notify.mobile_app_pixel")
    binding = tokens.consume(token, NOW)
    assert binding == Binding(
        verb="APPROVE",
        entry_id="entry-1",
        object_id="ap1",
        tag="mcharbor_approval_ap1",
        allowed_users=frozenset({"user-1"}),
        expires_at=LATER,
        device="notify.mobile_app_pixel",
    )
    assert tokens.consume(token, NOW) is None


def test_expired_none():
    tokens = ActionTokens()
    token = _mint(tokens, expires_at=NOW)  # it ends the moment it is reached
    assert tokens.consume(token, NOW) is None
    # An expired token is gone too: a later look with an earlier clock finds nothing.
    assert tokens.consume(token, NOW - timedelta(days=1)) is None


def test_unknown_none():
    tokens = ActionTokens()
    _mint(tokens)
    assert tokens.consume("not-a-token", NOW) is None
    assert tokens.consume("", NOW) is None
    assert tokens.consume(None, NOW) is None  # type: ignore[arg-type]
    assert tokens.consume(["x"], NOW) is None  # type: ignore[arg-type]


def test_tokens_unique_over_10k():
    tokens = ActionTokens()
    minted = {_mint(tokens) for _ in range(10_000)}
    assert len(minted) == 10_000
    # 16 random bytes in url-safe base64: 22 characters, no padding.
    assert {len(t) for t in minted} == {22}


def test_a_failed_check_after_consume_still_spent_the_token():
    tokens = ActionTokens()
    token = _mint(tokens)
    assert tokens.consume(token, NOW) is not None  # the caller may refuse afterwards
    assert tokens.consume(token, NOW) is None


def test_prune_drops_the_expired_tokens():
    tokens = ActionTokens()
    old = _mint(tokens, expires_at=NOW + timedelta(minutes=1))
    tokens.prune(NOW + timedelta(minutes=2))
    assert len(tokens) == 0
    assert tokens.consume(old, NOW) is None


def test_the_oldest_token_goes_first_at_the_cap():
    tokens = ActionTokens(max_open=3)
    minted = [_mint(tokens) for _ in range(5)]
    assert len(tokens) == 3
    assert [tokens.consume(t, NOW) is not None for t in minted] == [False, False, True, True, True]


def test_revoke_drops_every_token_of_one_notification_only():
    tokens = ActionTokens()
    mine = [_mint(tokens), _mint(tokens)]
    other = tokens.mint("ACK", "entry-1", "a1", "mcharbor_alert_a1", frozenset({"u"}), LATER)
    assert tokens.revoke("mcharbor_approval_ap1") == 2
    assert len(tokens) == 1
    assert all(tokens.consume(t, NOW) is None for t in mine)
    assert tokens.consume(other, NOW) is not None
    assert tokens.revoke("nothing") == 0


def test_the_binding_keeps_the_phone_entry_id():
    tokens = ActionTokens()
    token = _mint(tokens, device="notify.mobile_app_pixel", phone_entry_id="phone-1")
    binding = tokens.consume(token, NOW)
    assert binding is not None
    assert binding.phone_entry_id == "phone-1"


def test_the_repr_never_shows_a_token():
    tokens = ActionTokens()
    token = _mint(tokens)
    assert token not in repr(tokens)
    assert token not in repr(tokens.consume(token, NOW))
