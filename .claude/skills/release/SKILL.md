---
name: release
description: Use when the user asks to release, publish or tag a new version of the McHarbor Home Assistant integration (McHarbor-HA). Covers the version bump, changelog, local tests, PR, merge, tag and the release workflow.
---

# Release McHarbor-HA

A release is a calendar-version tag pushed on `main`. `.github/workflows/release.yml` runs on the tag: it checks that the tag matches `manifest.json`, builds `mcharbor.zip`, attests it and creates the GitHub release with generated notes. The workflow never creates or moves tags.

## Versions

- `YEAR.MONTH.RELEASE`, no leading zeros. `RELEASE` counts up within the month and restarts at 1 in a new month: after `2026.12.4` comes `2026.12.5`, and the first January release is `2027.1.1`.
- A beta adds `bN` (`2026.12.5b1`). The workflow marks it as a prerelease, not as latest.
- Find the last one with `gh release list -L 3` or `git tag`.

## Steps

1. **Start from an up-to-date main.**
   `git fetch origin`, `git switch main`, `git pull --ff-only`. Commits go on a branch, never directly on `main`.

2. **Branch.** For example `fix/<topic>` or `chore/release-<version>`.

3. **Bump and date.**
   - `custom_components/mcharbor/manifest.json`: set `"version"` to the new version (the workflow fails if the tag differs).
   - `CHANGELOG.md` (Keep a Changelog): rename `## [Unreleased]` to `## [<version>] - <YYYY-MM-DD>`, or add that section with `### Fixed` / `### Added` / `### Changed` entries written for users.
   - README: update it when behaviour that users see changes (Troubleshooting, Known limitations).

4. **Lint and test locally.**
   - Lint on Windows: `.venv/Scripts/ruff check .`
   - The Home Assistant test harness does not run on Windows (`fcntl`). Run pytest in Docker with the versions from `.github/workflows/tests.yml` (`PYTHON_VERSION`, `PHCC_VERSION`). The `mcharbor-ha-pip` volume keeps the venv between runs; the first install takes about 20 minutes, so run it in the background. Copy the source without `.venv` and `.git`, and do not pass `-p no:logging` (tests use `caplog`):

     ```bash
     docker volume create mcharbor-ha-pip
     MSYS_NO_PATHCONV=1 docker run --rm -v "Z:/projects/web/management/McHarbor-HA:/src:ro" -v mcharbor-ha-pip:/venv python:3.14 bash -c '
     mkdir /work && cd /src && tar --exclude=.venv --exclude=.git -cf - . | tar -xf - -C /work && cd /work
     [ -x /venv/bin/pytest ] || { python -m venv /venv && /venv/bin/pip install -q -r requirements_test.txt "pytest-homeassistant-custom-component==<PHCC_VERSION>"; }
     /venv/bin/python -m pytest -q -p no:cacheprovider --show-capture=no 2>&1 | grep -E "^(FAILED|ERROR)|^E  |passed|failed"'
     ```

5. **Commit, push and open the PR.** Use a conventional commit subject ending in `; release <version>`. Fill in `.github/PULL_REQUEST_TEMPLATE.md` honestly: leave the boxes for testing in a real Home Assistant against a real McHarbor unticked unless that testing was actually done.

6. **Wait for CI.** `gh pr checks <n> --watch`. Tests, Hassfest, HACS and Pinned actions must all pass.

7. **Merge** with a merge commit, as earlier PRs were: `gh pr merge <n> --merge --delete-branch`.

8. **Tag the merge commit and push the tag.**

   ```bash
   git switch main && git pull --ff-only
   grep '"version"' custom_components/mcharbor/manifest.json   # must equal the tag
   git tag -a <version> -m "<version>"
   git push origin <version>
   ```

   A repository rule restricts tag creation. The owner's account bypasses it, so the push prints "Bypassed rule violations"; that is expected. If the push is refused, the account cannot bypass the rule: stop and ask the user.

9. **Check the release.**
   - `gh run list --workflow release.yml -L 1`, then `gh run watch <id> --exit-status`.
   - `gh release list -L 2` should show the new version as `Latest` (unless it is a beta).
   - `gh release view <version> --json assets` should list `mcharbor.zip`.

10. **Report** the release URL, and tell the user what has not been checked in a real Home Assistant.

## Do not

- Move or delete a pushed tag, or re-run the release for an existing tag, without asking. Fix forward with the next version.
- Tag before the PR is merged, or tag a commit whose manifest version differs from the tag.
