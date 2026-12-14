# Neo Classic Manager

A standalone Windows tool that will inspect, install and update Deforum Neo Classic in an existing
Forge installation. What exists today is its **core** and a diagnostic command line: it inspects an
installation, checks for releases, downloads, verifies and unpacks an engine package into a
temporary folder, and **plans** what an installation would do. **Nothing is installed**, backed up or
restored, no Forge folder is changed, and there is no graphical interface yet.

No stable release has been published yet, so the public update catalog advertises neither the engine
nor the Manager.

The Manager has its own version (`VERSION` in this folder), independent of the engine's. It is not
part of the engine package.

## Layout

| Path | Content |
|---|---|
| `VERSION` | the only place the Manager version is written; the build reads it |
| `src/NeoClassicManager.Core/` | discovery, identity, integrity, update checks, package preparation and installation planning |
| `src/NeoClassicManager.Cli/` | diagnostic command line over the core |
| `tests/NeoClassicManager.Core.Tests/` | tests on temporary simulated installations and a simulated GitHub |

## Build and test

Requires Windows and the .NET 10 SDK (`global.json`). The core and the command line use only the
.NET libraries; xUnit and the test SDK are used by the tests. Run from this folder:

```sh
dotnet build NeoClassicManager.sln
dotnet test NeoClassicManager.sln
dotnet run --project src/NeoClassicManager.Cli -- inspect "<Forge folder>" [--json]
dotnet run --project src/NeoClassicManager.Cli -- check-updates ["<Forge folder>"]
dotnet run --project src/NeoClassicManager.Cli -- prepare-package [--keep]
dotnet run --project src/NeoClassicManager.Cli -- verify-package "<archive>" "<manifest>" [--extract [--keep]]
dotnet run --project src/NeoClassicManager.Cli -- plan-install "<Forge folder>" "<archive>" "<manifest>" [--no-full-backup] [--json]
dotnet run --project src/NeoClassicManager.Cli -- --version
```

The tests create junctions and temporary access-control entries under the temporary folder. They use
a simulated GitHub and never contact the real one.

The contract tests compare the C# manifest parser, catalog parser and archive verifier with the
Python release tooling. After changing the release schema, catalog or package format in
`tools/release`, regenerate or check the fixtures (Python 3.10+, Git):

```sh
python tests/NeoClassicManager.Core.Tests/Fixtures/make_manifest_fixtures.py [--check]
python tests/NeoClassicManager.Core.Tests/Fixtures/make_package_fixtures.py [--check]
```

To try preparation without a published release, build a package of the default `test` channel
(see `tools/release/README.md`) and pass both files to `verify-package ... --extract`.

## Command line

| Command | What it does |
|---|---|
| `inspect` | reports what is installed in a Forge folder; read-only |
| `check-updates` | reads the catalog and confirms advertised releases; with a folder, compares the installed version |
| `prepare-package` | downloads, verifies and unpacks the advertised **stable** engine release; there is no switch that lifts the stable requirement |
| `verify-package` | checks two local files of any channel; `--extract` also unpacks them, marked as local files |
| `plan-install` | plans an installation from two local package files; read-only for the Forge folder, always development-only |

| Exit code | Meaning |
|---|---|
| `0` | done; "no stable release" is a normal result of `check-updates` |
| `1` | failed or rejected: unreadable path, invalid catalog, release or package, blocked plan, file error, or cancelled |
| `2` | invalid input: wrong command line, or not an existing directory |
| `3` | `prepare-package`: there is no stable release this Manager may prepare |
| `4` | GitHub could not be checked: network, timeout or rate limit |

`prepare-package` and `verify-package --extract` remove their temporary folder before they exit;
`--keep` leaves it, prints its path, and leaves removing it to you.

`Ready for planning` means only that discovery was unambiguous. It is advisory: anything that
modifies files later must inspect again immediately before doing so.

## Read-only inspection

Inspection only reads attributes, directory listings and file contents. It creates nothing, runs no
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
deeper than 256 levels is rejected.

## Updates

`UpdateChecker` reads `tools/release/update.json` from the `classic-baseline` branch and applies the
rules of `validate_update_catalog.py` (64 KiB, strict UTF-8, no unknown, missing or duplicate
fields, exact tag and file names). An unknown schema version is reported separately from a damaged
catalog. The catalog parser has the nine-digit limit above; JSON nesting is limited to 64 levels.

For an advertised engine the release is looked up by its exact tag, never as "latest". It must be
published and not a prerelease, hold exactly one manifest and one archive asset of acceptable size,
and its manifest must be a `stable` manifest of that version. GitHub's size and SHA-256 digest of an
asset must agree when present (a digest of another form is rejected), and the tag, annotated or not,
must point to the manifest's source commit. For an advertised Manager only the presence of the
published executable is checked; **presence is not verification** of its content or publisher.

* The Manager must satisfy both `manager.minimum_supported_version` of the catalog and
  `minimum_manager_version` of the engine manifest before a package is eligible.
* Without a readable catalog there is no report, only a failure. If the release cannot be confirmed,
  an equal version is reported as `RemoteUnverified`, not `UpToDate`. That includes a catalog
  minimum that stops an old Manager before the release is looked up.
* Only an installation with Neo Classic metadata or Git origin is compared. Other or uncertain
  installations, including one recognized only by `VERSION` and a module, are never called outdated.
* A newer local version is reported as such; no downgrade is suggested. Modified files are a
  separate fact from an available update.

## Network

HTTPS GET only, with normal certificate validation, the system proxy, and no token, cookie or
authentication of any kind. Redirects are not followed automatically: each target is checked first,
at most five in a row.

| Request | Allowed addresses |
|---|---|
| catalog | exactly the catalog file on `raw.githubusercontent.com` |
| API | `api.github.com/repos/Bagdasar85/deforum-neo-classic/...` |
| release assets | `github.com/Bagdasar85/deforum-neo-classic/releases/download/...`, `release-assets.githubusercontent.com`, `objects.githubusercontent.com` |

GitHub answers a release download with a 302 to `release-assets.githubusercontent.com` (observed,
and listed by GitHub among the hosts needed for release assets); `objects.githubusercontent.com` is
its other documented host. If GitHub moves downloads elsewhere, the Manager refuses them until the
list is updated. Query strings of signed addresses are never included in messages.

| Limit | Value |
|---|---|
| catalog | 15 s |
| each API request | 20 s |
| manifest | 20 s |
| archive | 120 s in total, 30 s without data |

Each time limit covers the response body as well as the headers. Sizes are counted while reading,
so a missing or wrong `Content-Length` does not lift them. Downloads are not resumed or retried.
Anonymous GitHub API requests are rate limited (60 per hour); a limit is reported, not worked around.

## Package verification

`EngineArchiveVerifier` follows `verify_release.py`: exact name, size and SHA-256 of the archive;
one end record, a directory and local records that fill the file with nothing before, between or
after them; agreeing headers; only stored or deflated entries with no encryption, data descriptor,
extra field, comment, link or special attribute; exactly the manifest's paths, safe on Windows; and
for every file its size, CRC-32 and SHA-256, plus the `VERSION` inside. Limits: 32 MiB archive,
2 MiB manifest, 32 MiB per file, 64 MiB expanded, 2,000 entries, 200-character paths.

Decompression is .NET's `DeflateStream`, which by itself returns the complete output of a stream
missing its last byte and ignores bytes after its end. The verifier therefore hands it one byte per
read: a request beyond the last byte means the stream never ended, unread bytes mean something
follows it. This is the Python verifier's end-of-stream and unused-data check. It relies on how
`DeflateStream` reads its source, which the contract tests pin; run them after a .NET upgrade.

The Manager never accepts what Python rejects in the contract cases. It is deliberately stricter in
two, neither of which the release builder writes: a per-entry disk number other than zero, and a
last directory record whose name length runs past the directory.

**Integrity is not authenticity.** Matching hashes show that the files are the ones the manifest
describes. There is no signature, so a compromise of both on the release would not be detected, and
nothing protects against an older catalog being served.

## Temporary files

A package is prepared in `%TEMP%\NeoClassicManager\<random id>\`: the archive, the manifest exactly
as received, and `verified-content\` with the managed files only. The folder is new for every
operation and held by a lock file. A download keeps a `.partial` name until its size and hash are
right. Files are created exclusively, never through a junction or link, and after extraction the
folder is checked against the manifest again.

On failure or cancellation the operation removes what it created and nothing else: a foreign file
found there is left, and reported as a cleanup failure. A successful `PreparedPackage` owns the
folder until it is disposed (or kept). Nothing removes folders left by a process that was killed.
The verification is a snapshot; installing will have to check what it installs.

## Installation planning

`InstallationPlanner.Plan(folder, preparedPackage, options)` combines discovery with a verified
package into an `InstallationPlan`. It reads the selected Forge folder and the package and writes
nothing. It inventories only the one extension directory that would be replaced.

| Part | Role |
|---|---|
| `InstallationPlanner` | package eligibility, operation, paths, volume checks, diagnostics |
| `InstallationInventory` | every object of the existing extension, with size and SHA-256 |
| `PreservationPlanner` | classification against the previous and new manifests; what is kept |
| `StorageEstimator` | free space the proposed transaction needs |
| `FileSystemFacts` | final path, volume, file system, drive type and free space, as Windows reports them |

**A plan is an advisory snapshot.** It authorizes nothing, is not read back from disk, and every
check has to be repeated by whoever executes it.

### Operation

| Operation | When |
|---|---|
| `Install` | no Deforum is installed and discovery was complete |
| `Replace` | one original, third-party or unknown Deforum, or a Neo Classic whose version cannot be told |
| `Update` | one Neo Classic (release, development or source) older than the package |
| `Reinstall` | the same version, including a damaged or modified copy; there is no separate repair |
| `Blocked` | see the blocking diagnostics |

* A newer installed Neo Classic is blocked. There is no downgrade switch.
* `VERSION` that disagrees with the installed manifest makes the version unknown: `Replace`.
* `NeoClassicProbable` is not treated as Neo Classic, so its version number is not compared and it
  is replaced with complete preservation. Check the warning before confirming such a plan.
* Also blocked: several candidates, partial or contradicting evidence, an unrelated object in
  `extensions/sd-forge-deforum`, a missing `extensions` folder (it is not created), redirected,
  ambiguous or unreadable objects, an incomplete inventory, a changed or too new package, an
  unsuitable volume, too little or unknown free space, and a data folder that is not known to be
  the Manager's.

### Packages

A production plan needs an `OfficialStableRelease` package of the `stable` channel. A `LocalFiles`
package gives a `DevelopmentOnly` plan, and no option lifts this. The package must still be owned
(not disposed or kept), the Manager must meet `minimum_manager_version`, and the manifest bytes and
extracted files are checked again: changed, missing, added or redirected content blocks. This still
says nothing about who published the package.

### Inventory

Hidden files, empty directories, `.git`, Python caches, models and presets are all listed; nothing is
filtered out. Reparse points are recorded and never entered, and they block, as do unreadable
objects, names Windows would resolve to something else, names differing only in letter case and
files that change while being read. The limits are 200,000 objects and 64 levels; reaching one
blocks. There is **no byte limit**, so large user data is hashed in full, which takes time and can be
cancelled. NTFS alternate data streams are not listed.

### Classification and preservation

The installed `.deforum-release.json` is the baseline: **previous manifest, actual files, new
manifest**. It is local information, not proof of who published anything.

| Existing object | Planned |
|---|---|
| unchanged managed file, still shipped | replaced |
| unchanged managed file, no longer shipped | retired from the active folder |
| modified managed file, shipped or not | preserved |
| missing managed file | restored if still shipped |
| additional file or folder, also one at a path the new release uses | preserved |
| modified `scripts/default_settings.txt` | preserved; the new release's defaults are installed |
| ordinary Python cache | left out of a selective copy |
| installation metadata | replaced |
| unsafe or unreadable object | blocks |

An ordinary cache is a file directly inside `__pycache__`, named `name.cpython-NNN[.opt-N].pyc` (or
`.pyo`, `pypy`) and starting with a compiled-file header. Anything else in such a folder, and any
`.pyc` elsewhere, is preserved. Nothing old is merged into the new installation and settings are not
migrated.

**Without a usable previous manifest the whole directory must be preserved**: original Deforum,
forks, development deployments, source checkouts, an invalid manifest, or a `VERSION` that
contradicts it.

Three things are separate:

* **Temporary rollback protection** is required whenever something is replaced: the old directory is
  renamed aside and kept until success. No option affects it.
* **Full backup** is on by default. With a usable manifest it can be switched off
  (`--no-full-backup`); modified and additional files are still preserved.
* **Mandatory complete preservation** ignores that switch.

One full snapshot also satisfies the selective requirement, so there is never a second copy. A later
full restore is possible only when a full snapshot was planned.

### Work folders

The data root is `NeoClassicManager` in the portable wrapper, or in the WebUI folder when there is no
wrapper. The wrapper is claimed only if the folder is called `webui` and `run.bat` or
`environment.bat` is beside it, so selecting either folder gives the same root. Short names and
substituted drives are resolved first. It holds `backups/`, `preserved-user-files/`, `staging/`,
`recovery/` and `logs/`. **None is created by planning.**

Nothing marks a data folder as the Manager's yet, so an existing one passes only if it is empty or
holds nothing but those five folders, all empty. Anything in `staging/` or `recovery/` is reported as
unfinished work. The transaction stage has to define an ownership marker and teach the planner to
accept it, or the Manager's own data would block the second run.

Only local NTFS or ReFS on a fixed or removable drive is accepted, with the extensions folder and the
data root on one volume.

### Storage estimate

Assumed strategy: copy the new release into staging on the Forge volume; write **one** permanent copy
(full or selective); rename the old directory aside and the staging into place. Renames on one volume
cost nothing, so the old installation is not counted again. The estimate adds cluster rounding,
1 KiB per object, journal and metadata allowances and a margin of 10 % or 128 MiB, whichever is
larger. A different strategy has to estimate again, and a sufficient estimate does not guarantee that
a later write succeeds. Nothing is reserved or test-written.

### Required before execution

A plan lists them; none is established by planning. The user confirms; **Forge is verified to be
stopped** (planning works while it runs and does not look); an exclusive lock is held; discovery,
inventory, package, paths, volume and free space are checked again; and the package is a production
one. Executing must also keep what a plain copy would drop, such as alternate data streams and
read-only or hidden attributes.

## Not yet implemented

Installation, replacement, copying preserved files, backup, restore and rollback, transaction lock
and journal, crash recovery, Forge process checks, settings, localization, the WinForms window,
publishing a portable executable, self-update, signing and protection against catalog rollback.

The future WinForms application is to reference `NeoClassicManager.Core`, call
`InstallationInspector.Inspect` and `InstallationPlanner.Plan` off the UI thread, and await
`UpdateChecker.CheckAsync` and `PackageService.PrepareStableAsync` with a cancellation token and an
`IProgress<OperationProgress>`. Results carry enums (`FailureKind`, `DiagnosticCode`, statuses) so
that all user-facing text can be localized in the application; `Detail` strings are technical and
English.
