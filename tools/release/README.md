# Engine release packaging

Builds the engine package from a committed Git revision and verifies it independently.
Development tooling only: it is not part of the installed extension, and it never tags,
publishes or touches a Forge installation. The builder and verifier work locally; only the
manual GitHub workflow uploads, and only to a draft release.

Release workflow, update catalog and release procedure: [PUBLISHING.md](PUBLISHING.md).

| File | Purpose |
|---|---|
| `build_release.py` | build the ZIP and its manifest |
| `verify_release.py` | check a ZIP against its manifest, without a Git checkout |
| `release_common.py` | package policy, limits, path rules, ZIP writer |
| `update.json` | catalog of published stable releases (currently none) |
| `validate_update_catalog.py` | check the catalog, offline or against GitHub |
| `github_releases.py` | GitHub API client: read, create a draft, upload |
| `release_workflow.py` | steps of the release workflow |
| `tests/` | focused tests |

## Requirements

Python 3.10 or newer (standard library only). The builder and the tests also need Git on `PATH`.
The verifier needs `verify_release.py` and `release_common.py` only.

## Build

```sh
python tools/release/build_release.py --revision <commit> --output-dir <directory>
```

| Option | Meaning |
|---|---|
| `--revision` | required. SHA, tag, branch or `HEAD`; resolved to the full commit SHA |
| `--output-dir` | required. Must be outside the source working tree |
| `--repo` | source repository; defaults to the one containing the script |
| `--channel` | `test` (default) or `stable` |
| `--minimum-manager-version` | `N.NNN`, default `1.001` (no Manager has been released yet) |

The selected commit alone determines contents and metadata, including `VERSION`. Files are read
as Git blobs, so local edits, untracked files and line-ending settings have no effect.

Output, never overwritten:

```
Deforum-Neo-Classic-<VERSION>.zip
Deforum-Neo-Classic-<VERSION>.manifest.json
```

The builder runs the verifier on the result before writing anything.

## Verify

```sh
python tools/release/verify_release.py <archive.zip> <archive.manifest.json>
```

The archive must keep its original file name. Nothing is extracted to disk.

## Exit codes

`0` success · `1` build or verification failed (reason on stderr) · `2` wrong command line.

## Package contents

ZIP entries are relative to the extension root; there is no enclosing folder.

* **Included:** `scripts/`, `javascript/`, `assets/`, `docs/`, `install.py`, `preload.py`,
  `requirements.txt`, `requirements-wan.txt`, `style.css`, `VERSION`, `README.md`, `LICENSE`,
  `THIRD_PARTY_NOTICES.md`.
* **Excluded:** `.github`, `.vscode`, `.gitignore`, `.gitattributes`, `tests`, `tools`,
  `pytest.ini`, `requirements-dev.txt`, `CONTRIBUTING.md`, `__pycache__`, `*.pyc/*.pyo/*.pyi`,
  and `scripts/deforum_helpers/parseq_adapter_test.py` (a unit test).
* **Build stops** on: any other root entry, a `tests`, `testdata` or `.git*` directory inside an
  included one, a symlink or submodule, a non-ASCII or Windows-unsafe file name.

Exclusions are exact, not by name pattern: `diml_indoor_test.py` and `diml_outdoor_test.py`
are imported at runtime and are shipped. Upstream notebooks and sample images under
`scripts/deforum_helpers/src/` are shipped too.

The tracked CLIPSeg weight `scripts/deforum_helpers/src/clipseg/weights/rd64-uni.pth` is a
required file of the package. Its redistribution has not been cleared (see below).

The development deployment (`tools/deployment`) is separate and unchanged; unlike this package
it still copies the unit test listed above.

## Manifest (schema 1)

External JSON, not stored in the ZIP.

| Field | Content |
|---|---|
| `schema_version` | `1` |
| `product` | `deforum-neo-classic` |
| `version` | contents of `VERSION` at the commit |
| `channel` | `test` or `stable` |
| `source_commit` | full commit SHA |
| `release_tag` | `engine-v<version>` |
| `minimum_manager_version` | `N.NNN` |
| `installation.directory_name` | `sd-forge-deforum` |
| `archive` | `filename`, `sha256`, `size_bytes` |
| `compatibility` | `target` (`Forge Neo`), `tested_configurations` (the builder writes an empty list) |
| `files` | every ZIP entry, sorted: `path`, `size_bytes`, `sha256` |

Unknown, missing or duplicate fields are rejected.

## What the verifier rejects

Schema, product, version, tag or directory errors; archive name, size or hash mismatch;
missing, unlisted, duplicate or altered files; `VERSION` inside the archive differing from the
manifest; files the package policy excludes; missing required files; absolute, drive, UNC or
`..` paths, alternate data streams, reserved device names, trailing dot or space, case-insensitive
and file/directory collisions; symlinks and special entries; encryption, unknown compression,
extra fields, comments, or any data outside the ZIP records.

Limits: 2000 files, 32 MiB per file, 64 MiB expanded, 32 MiB archive, 2 MiB manifest,
200-character paths.

## Determinism

The same commit, tool version and options give byte-identical ZIP and manifest in the same
build environment. Entries are sorted, timestamps fixed to 1980-01-01, ZIP metadata and JSON
serialization fixed, and no clock time or local path is recorded.

Compressed bytes depend on the compression library. Measured on Windows x64 with the 1.039
baseline: Python 3.10, 3.11 and 3.13 with zlib 1.2.13 to 1.3.2 gave identical output; Python 3.14
with zlib-ng did not (its package still verifies). Other environments are unverified. Build a
release with one chosen interpreter and publish that build's own manifest.

## Local verification is not a release

A package that builds and verifies is a local artifact. `--channel stable` only sets the label.
Still open before any public release:

* license and resource audit, including the CLIPSeg weight and bundled third-party code;
* publisher authenticity: SHA-256 proves the two files match each other, not who made them
  (no signing or trust policy exists);
* runtime QA and a record of tested Forge configurations;
* explicit approval to publish.

## Tests

```sh
python -m unittest discover -s tools/release/tests -p "*_test.py"
```
