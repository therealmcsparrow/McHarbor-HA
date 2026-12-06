# Contributing to the McHarbor integration

Thank you for helping with the McHarbor integration for Home Assistant. This page covers how to report a problem, suggest an idea, set up the project and send a change. The community rules are in the [Code of Conduct](CODE_OF_CONDUCT.md).

## Report a bug

Open a [new issue](https://github.com/therealmcsparrow/McHarbor-HA/issues/new/choose) and choose **Bug report (McHarbor integration)**. The form asks for the integration, McHarbor and Home Assistant versions, the steps to reproduce the problem and the relevant log lines. Never paste your API key or your McHarbor address.

## Suggest an idea

For a question or a rough idea, start a [discussion](https://github.com/therealmcsparrow/McHarbor-HA/discussions). If you know exactly what should change, open a **Feature request (McHarbor integration)** issue and describe the problem you want solved as well as the change you have in mind. Changes to McHarbor itself belong with McHarbor, not here.

## Report a security problem

Do not open a public issue for a security problem. Report it privately: open the **Security** tab and choose **Report a vulnerability**. [SECURITY.md](SECURITY.md) lists what to include and when to expect a reply.

## Project layout

-   `custom_components/mcharbor/` holds the integration: the API client (`api/`), the config flow, the coordinator, the entities, the live event stream and the approvals.
-   `tests/` holds the pytest suite.

The integration needs Home Assistant 2026.10 or newer.

## Set up and test

1.  Install the test dependencies: `pip install -r requirements_test.txt` and the `pytest-homeassistant-custom-component` version named in `.github/workflows/tests.yml`.
2.  Run `ruff check .` and `python -m pytest -q`. Both must pass, and a new behaviour needs a test.
3.  Check your change in a real Home Assistant against a real McHarbor. A disposable Home Assistant container is enough. Copy `custom_components/mcharbor` into its configuration folder, restart Home Assistant, then open Settings, System, Logs and look for errors from `mcharbor`.

## Checks on GitHub

The Validate and Tests workflows run on every push and pull request; Validate also runs once a week. Check the result on your pull request before you ask for a review. They run:

-   **Hassfest**, Home Assistant's check of the integration: the manifest, the config flow and the translations.
-   **HACS**, the HACS action with the `integration` category.
-   **Pinned actions**, which fails when a workflow uses an action that is not pinned to a full commit id.
-   **Tests**, which runs Ruff and the pytest suite.

Keep these rules in mind when you change the integration folder:

-   Versions are calendar versions, YEAR.MONTH.RELEASE with no leading zeros: `2026.12.1` is the first release in December 2026, `2026.12.2` the next. A beta adds `bN`, for example `2026.12.2b1`. The `version` in `manifest.json` matches the release tag.
-   Text in `strings.json` and `translations/en.json` must not contain URLs; pass them as description placeholders instead.
-   The API key must never appear in logs, exceptions, diagnostics, entity attributes or `repr`.

## Commit messages

Use a short prefix that names the kind of change, followed by a plain description, for example `fix: keep polling when the event stream drops`. Common prefixes are `feat`, `fix`, `docs`, `test`, `ci` and `chore`.

## Pull requests

Open pull requests against `main`. The pull request template asks for a summary, the linked issue, the checks you ran and the versions you tested on. Keep each pull request to one change where you can.

## Documentation

When behaviour changes, update the README and the [CHANGELOG](CHANGELOG.md) in the same pull request.

## Licence

The McHarbor integration is released under the Apache License 2.0 (see [LICENSE](LICENSE)). By sending a contribution, you agree that it is released under the same licence.
