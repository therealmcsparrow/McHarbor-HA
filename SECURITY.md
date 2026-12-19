# Security policy

## Supported versions

Security fixes go to the latest release of this integration.

## Report a vulnerability

Report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability** ([direct link](https://github.com/therealmcsparrow/McHarbor-HA/security/advisories/new)).

Please do not open a public issue for a security problem. Include:

- what you found and where
- the integration version and Home Assistant version
- steps to reproduce

Never send a real API key. If a key may have leaked, revoke it in McHarbor first.

## What to expect

We fix security issues within 14 days of a confirmed report. We will tell you when we confirm it and when the fix ships.

## Scope

This policy covers the code in this repository. Problems in McHarbor itself or in Home Assistant belong with their own maintainers.

## For users

Keep the API key narrow and leave `approvals.run` and `account.self.manage` off unless you need to run approved actions from Home Assistant. Prefer `approvals.run` (McHarbor 2026.12.03 or later). Use `account.self.manage` only on an older McHarbor, because it also opens password, MFA, profile and sudo. See the README.
