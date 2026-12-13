# Releases and update discovery

Nothing here publishes on its own. A push never creates a release, the workflow prepares drafts
only, and `update.json` changes only by a separate commit.

## Versions, tags and assets

| Product | Version | Tag | Assets |
|---|---|---|---|
| Engine | `VERSION` file, `N.NNN` | `engine-v<version>` | `Deforum-Neo-Classic-<version>.zip`, `Deforum-Neo-Classic-<version>.manifest.json` |
| Manager (future) | its own `N.NNN` | `manager-v<version>` | `Neo-Classic-Manager-<version>-win-x64.exe` |

The two version sequences are independent. Stable engine releases use the development version
numbers and may skip some; the newest commit is not necessarily the newest stable release. There
is no separate stable branch. A published tag or asset is never moved or replaced: a correction
gets a new version.

GitHub's "latest release" is not used: it could be either product.

## Update catalog

`tools/release/update.json` is the discovery endpoint:

```
https://raw.githubusercontent.com/Bagdasar85/deforum-neo-classic/classic-baseline/tools/release/update.json
```

This address is a contract with released Managers: do not move the file or rename the branch.

| Field | Released product | No stable release |
|---|---|---|
| `schema_version` | `1` | `1` |
| `engine.latest_version` | `N.NNN` | `null` |
| `engine.release_tag` | `engine-v<version>` | `null` |
| `engine.manifest_filename` | `Deforum-Neo-Classic-<version>.manifest.json` | `null` |
| `manager.latest_version` | `N.NNN` | `null` |
| `manager.minimum_supported_version` | `N.NNN`, not newer than latest | `null` |
| `manager.release_tag` | `manager-v<version>` | `null` |
| `manager.download_filename` | `Neo-Classic-Manager-<version>-win-x64.exe` | `null` |

Each product is either fully filled or fully `null`, independently of the other. Versions compare
numerically (`10.000` is newer than `9.999`). The catalog holds no URLs; asset addresses are built
from the fixed repository, the tag and the file name. Unknown or duplicate fields are invalid, and
the file is limited to 64 KiB.

### Validation

```sh
python tools/release/validate_update_catalog.py [catalog.json]            # offline
python tools/release/validate_update_catalog.py [catalog.json] --online   # against GitHub
```

Exit codes: `0` valid · `1` invalid · `2` wrong command line · `3` GitHub could not be checked.

`--online` reports each product as `no_release`, `published`, `draft`, `prerelease`,
`missing_release`, `missing_asset`, `inconsistent` or `unreachable`. A tag without a published
release counts as missing. For the engine it downloads both assets, runs the package verifier,
requires channel `stable` and checks that the tag still points to the manifest's source commit.
For the Manager it checks only that the asset exists: there is no Manager package format yet.

Anonymous requests cannot see drafts (they appear as `missing_release`) and are rate limited. To
tell them apart, set `GITHUB_TOKEN` in your own shell to a token with push access. Do not store it
in the repository.

## Workflow: Build engine release

`.github/workflows/build-engine-release.yml`, started by hand (Actions → Build engine release →
Run workflow).

| Input | Meaning |
|---|---|
| `mode` | `build-only` (default) or `draft-release` |
| `source_revision` | required: commit SHA, 7 to 40 hex characters |
| `release_tag` | `draft-release` only: the existing `engine-v<version>` tag; otherwise empty |

The release tooling is taken from the branch the workflow is started on; the selected revision is
only read and packaged, never executed.

* **build-only:** builds with channel `test`, verifies, uploads ZIP and manifest as a workflow
  artifact (kept 14 days) and writes version, commit, file count, size, SHA-256, Python and zlib to
  the run summary. Token permission: `contents: read`.
* **draft-release:** must be started on `classic-baseline`. Requires the tag to exist, to match
  `VERSION` and to point to the selected commit. Builds with channel `stable`, verifies, then a
  second job (the only one with `contents: write`) re-verifies and creates a **draft** release with
  both assets. It refuses if any release, draft or published, already exists for the tag.

Build environment: `windows-2022`, Python `3.13.17`, actions pinned by commit SHA. Change the
Python version only deliberately; see "Determinism" in [README.md](README.md). The same version on
a runner and on a local machine may still carry a different zlib, so publish and record the hashes
of the workflow's own files.

## Releasing an engine version

Each step needs the Owner's authorization; authorizing one does not authorize the next.

1. Accept an exact engine version and commit.
2. Satisfy the release gates below.
3. Create and push the tag: `git tag engine-v<version> <commit>`, `git push origin engine-v<version>`.
4. Run the workflow in `draft-release` mode.
5. Inspect the draft: tag, commit, notes and both assets. A draft is not evidence of runtime
   testing or approval.
6. Publish the draft on GitHub.
7. Verify the published release: write the new values to a copy of `update.json` and run
   `validate_update_catalog.py <copy> --online`.
8. Commit that content as `tools/release/update.json` on `classic-baseline`.

Until step 8 the catalog keeps advertising the previous stable release, so a failure earlier
leaves users unaffected.

A tag ruleset that forbids moving or deleting `engine-v*` and `manager-v*` tags is recommended;
the workflow can detect a moved tag but cannot prevent one.

## When preparation fails

| Failure | What to do |
|---|---|
| Request rejected before the build | Correct the inputs or the tag and run again. Nothing was created |
| Build or verification failed | Fix the cause in a new commit; if already tagged, use a new version |
| Draft creation or upload failed | An incomplete draft may remain. Inspect it, delete it on GitHub by hand, run again |
| "A draft already exists" | Same as above. The workflow never edits or deletes releases |
| Problem found after publication | Do not replace assets. Release a new version and point the catalog to it |

## Contract for the future Manager

No Manager exists yet. It is expected to:

* fetch the catalog asynchronously at startup, with a timeout and a size limit, over HTTPS;
* read `null` versions as "no stable release available", not as an error or as "up to date";
* treat an unreachable or invalid catalog as "unknown", never as "up to date";
* on an unsupported `schema_version`, disable online install and update and point to the project's
  releases page for a newer Manager;
* compare its own version with `manager.latest_version` and offer the official download link for
  a newer one, never replacing its own executable;
* when older than `manager.minimum_supported_version`, block online install and update;
* keep local inspection, restore and recovery working in all of the above cases;
* resolve engine and Manager assets independently, from their own tags;
* before installing, verify the downloaded manifest and archive (version, tag, channel `stable`,
  hashes, path safety and `minimum_manager_version`).

A Manager build workflow will be added when there is a Manager to build.

## Release gates still open

* license and third-party resource audit, including the tracked CLIPSeg weight;
* publisher authenticity: no signing or trust policy, and no protection against a rolled-back catalog;
* security review of the extension's HTTP routes, including remote exposure;
* runtime QA and a record of tested Forge configurations;
* a first live run of the workflow (it has not been executed on GitHub);
* explicit approval to publish.
