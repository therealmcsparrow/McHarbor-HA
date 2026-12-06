# fix-final report

Branch `feat/ha-integration`, base 6cc2740. One commit: `fix(final): ...`.
Final run: `481 passed in 125.24s`; `ruff check .` -> `All checks passed!`.

| Item | Change | Test | Proof it failed first |
|---|---|---|---|
| I-1 | `strings.json` and `translations/en.json`: "Give it nothing more." replaced in the `user` step and in `reauth_confirm` (both list the required permissions) by a warning that `containers.manage` and `stacks.manage` also allow exec, creating containers and compose edits, and that a view-only key is enough for monitoring. The `reconfigure` step asks for no key, so it is unchanged. | `tests/test_strings.py` (new): files identical; both steps carry the warning | 4 failed, 1 passed before the edit |
| I-2 | `diagnostics.py`: before `return original`, an IPv4 search runs over the v6 candidate (`_V4_ONLY`, same IPv4 branch as `_ADDRESS`). The candidate is a few dozen characters, so the scan stays linear. | `test_redact_strings_bypasses_and_versions`: `a:b:`, `dead:beef:`, `12:30:`, `abc:def:` + IPv4, embedded in text, the 8-group case, and `a:b:2026.11.0` / `12:30:0.14.2` kept | 5 failed, 29 passed before the fix (the 8-group case already passed). The linear-time test still passes. |
| I-3 | New `api/limits.py` holds `MAX_SSE_FRAME_BYTES` and `MAX_RESPONSE_BYTES`; `api/client.py` and `api/sse.py` import `.limits`. The constants are removed from `const.py` (nothing else used them, so no re-export). `grep "\.\.const\|from \.\." custom_components/mcharbor/api/` returns nothing. | `test_api_package_is_self_contained` (new): no import with level above 1 and no `custom_components` import | Failed: "client.py imports above api/: ..const" |
| I-4 | `approvals.py`: `_approval_store()` builds the Store (same key as before) and `async_remove_approval_store()` calls `Store.async_remove()`. `async_remove_entry` in `__init__.py` calls it. Reload and unload are untouched. | `test_removing_the_entry_deletes_the_approval_store` (new). `test_stored_ids_survive_unload` still passes. | Failed: the key was still in `hass_storage` after removal |
| Nit | `test_resume_with_nothing_stored_asks_nothing` now asserts `get_my_approvals.assert_not_called()`. | same test | With the `if not self._owned: return` line removed: "Expected 'get_my_approvals' to not have been called. Called 2 times." (1 failed). Line restored. |

No behaviour change besides these. The key never reaches logs, exceptions or repr; no removal action and no retry were added.

Concern: an extra reload test (store kept on reload) was tried and dropped. It hit a pre-existing "attached to a different loop" error from the real aiohttp connector in the test harness. `test_stored_ids_survive_unload` covers the same guarantee.
