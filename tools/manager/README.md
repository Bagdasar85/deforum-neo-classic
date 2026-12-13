# Neo Classic Manager

A standalone Windows tool that will inspect, install and update Deforum Neo Classic in an existing
Forge installation. What exists today is its **read-only core** and a diagnostic command line.
Nothing is installed, downloaded or changed, and there is no graphical interface yet.

The Manager has its own version (`VERSION` in this folder), independent of the engine's. It is not
part of the engine package.

## Layout

| Path | Content |
|---|---|
| `VERSION` | the only place the Manager version is written; the build reads it |
| `src/NeoClassicManager.Core/` | discovery, identity, manifest, integrity and version logic |
| `src/NeoClassicManager.Cli/` | diagnostic command line over the core |
| `tests/NeoClassicManager.Core.Tests/` | tests on temporary simulated installations |

## Build and test

Requires Windows and the .NET 10 SDK (`global.json`). The core and the command line use only the
.NET libraries; xUnit and the test SDK are used by the tests. Run from this folder:

```sh
dotnet build NeoClassicManager.sln
dotnet test NeoClassicManager.sln
dotnet run --project src/NeoClassicManager.Cli -- inspect "<Forge folder>" [--json]
dotnet run --project src/NeoClassicManager.Cli -- --version
```

The tests create junctions and temporary access-control entries under the temporary folder.

The manifest tests compare the C# parser with the Python release verifier. After changing the
release schema or policy in `tools/release`, regenerate or check the fixtures (Python 3.10+, Git):

```sh
python tests/NeoClassicManager.Core.Tests/Fixtures/make_manifest_fixtures.py [--check]
```

## Command line

| Exit code | Meaning |
|---|---|
| `0` | the folder was inspected; read the report for what was found |
| `1` | inspection failed: redirected or unreadable path, or cancelled |
| `2` | invalid input: wrong command line, or not an existing directory |

`Ready for planning` means only that discovery was unambiguous. It is advisory: anything that
modifies files later must inspect again immediately before doing so.

## Read-only scope

The core only reads attributes, directory listings and file contents. It creates nothing, runs no
Git, Python or launch script, imports nothing from the installation and makes no network request.
It looks only inside the selected folder; it does not search other drives, follow Git worktree
pointers or scan external model, preset or output folders.

Junctions, symbolic links and every other reparse point (including cloud placeholders) are never
followed, in the selected path, its parent folders or below. What cannot be read or is redirected
is reported as uncertainty, never as "not installed". Network locations can be inspected but are
marked unsupported for installation.

## Forge detection

Both the portable wrapper (`<root>/webui/...`) and the WebUI folder itself are accepted. A folder is
recognized as Forge when it has `launch.py`, `webui.py`, `modules/extensions.py` and at least two of
`modules_forge/initialization.py`, `modules_forge/forge_version.py` and
`backend/memory_management.py`. A WebUI without any of those three is reported as generic, not Forge.
The markers follow Forge Neo (`Haoming02/sd-webui-forge-classic`, branch `neo`).

**Recognized structure is not tested compatibility.** No Forge configuration has a recorded test
result, so a recognized installation is reported as `Untested`.

Not handled: an extensions folder moved with a command-line option, and `extensions-builtin`.

## Deforum identity

Every immediate child of `extensions` is examined, whatever its name, including disabled ones. A
Deforum family installation is recognized by its structure (`scripts/deforum.py` and
`scripts/deforum_helpers/{args,render,settings}.py`) together with its UI registration and
command-line options. Partial evidence is listed separately and blocks planning, as do several
installations, an unrelated object in `extensions/sd-forge-deforum`, or contradicting metadata.

| Identity | Evidence |
|---|---|
| `NeoClassicRelease` | a valid `.deforum-release.json` |
| `NeoClassicDevelopment` | `.deforum-deploy.json` written by the development deployment |
| `NeoClassicSource` | Git `origin` is `github.com/Bagdasar85/deforum-neo-classic` |
| `NeoClassicProbable` | only `VERSION` and the Neo Classic overview module |
| `KnownUpstream` | Git `origin` is `github.com/Tok/sd-forge-deforum` |
| `ThirdParty` | Git `origin` is another server repository |
| `ConflictingProvenance` | the sources above contradict each other |
| `UnknownProvenance` | Deforum, but nothing says where it came from |

A version is reported only when the manifest or a well-formed `VERSION` file states one.

## Integrity is not identity

All provenance information is local and can be written by anyone, so no identity is "verified".
Integrity is a separate statement: whether the installed files match the **local** manifest.

| State | Meaning |
|---|---|
| `MatchesLocalManifest` | every managed file has the listed size and SHA-256 |
| `Modified` | some managed files differ |
| `Incomplete` | some managed files are missing |
| `Unverified` | there is no manifest, as in development deployments and Git checkouts |
| `InspectionFailed` | unreadable or redirected files, a limit, cancellation or an unusable manifest |

Files the manifest does not list are reported as unmanaged and do not change the state. Installation
metadata and compiled files inside `__pycache__` are not counted among them. A `.git` folder is
listed but not opened. Listing stops at 20,000 entries or 32 levels and then says so.

## Manifest compatibility

Schema 1 as written by `tools/release/build_release.py`. The parser applies the same field, limit,
path and required-file rules as `verify_release.py`; the Python files are the authority. Two
differences, both stricter here: a version's major part is limited to nine digits, and JSON nested
deeper than 256 levels is rejected. The release archive is not read or extracted.

## Not yet implemented

Release catalog and downloads, archive verification and extraction, installation, backup, restore
and rollback, Forge process checks, settings, localization, the WinForms window, publishing a
portable executable and self-update.

The future WinForms application is to reference `NeoClassicManager.Core` and call
`InstallationInspector.Inspect` off the UI thread with a cancellation token. Results carry enums and
`DiagnosticCode` values so that all user-facing text can be localized in the application; `Detail`
strings are technical and English.
