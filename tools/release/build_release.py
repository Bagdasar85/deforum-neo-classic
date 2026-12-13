#!/usr/bin/env python3
"""Build a deterministic engine release package from a committed Git revision.

Reads Git objects only: the working directory is neither packaged nor modified.
Nothing is tagged, uploaded or published.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import release_common as rc
from release_common import ReleaseError
from verify_release import verify_bytes

# There is no Manager release yet; this is the first planned Manager version.
DEFAULT_MINIMUM_MANAGER_VERSION = '1.001'


def _git(repo, *args, stdin=None):
    # Inherited GIT_* variables could point Git at another repository than `repo`.
    env = {k: v for k, v in os.environ.items()
           if k not in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE')}
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    try:
        result = subprocess.run(['git', '-C', str(repo), *args], input=stdin, capture_output=True, env=env)
    except OSError as e:
        raise ReleaseError(f'cannot run git: {e}') from None
    if result.returncode != 0:
        message = result.stderr.decode('utf-8', 'replace').strip()
        raise ReleaseError(f'git {args[0]} failed: {message or "exit code %d" % result.returncode}')
    return result.stdout


def resolve_commit(repo, revision):
    out = _git(repo, 'rev-parse', '--verify', '--end-of-options', f'{revision}^{{commit}}')
    return out.decode('ascii').strip()


def list_package_files(repo, commit):
    """(path, blob id, executable) of every file to package; validates the whole tree."""
    listing = _git(repo, 'ls-tree', '-r', '-z', '--full-tree', commit)
    selected = []
    for record in listing.split(b'\0'):
        if not record:
            continue
        meta, raw_path = record.split(b'\t', 1)
        mode, kind, blob = meta.decode('ascii').split(' ')
        path = raw_path.decode('utf-8', 'replace')
        if kind != 'blob' or mode not in ('100644', '100755'):
            raise ReleaseError(f'unsupported Git entry (mode {mode}, {kind}): {path!r}')
        if rc.is_excluded(path):
            continue
        violation = rc.policy_violation(path)
        if violation:
            raise ReleaseError(f'{violation}: {path!r}. The repository layout changed; '
                               'update the package policy in release_common.py after review.')
        selected.append((path, blob, mode == '100755'))
    rc.check_path_set([path for path, _, _ in selected])
    if len(selected) > rc.MAX_ENTRIES:
        raise ReleaseError(f'{len(selected)} files exceed the limit of {rc.MAX_ENTRIES}')
    return selected


def read_blobs(repo, blobs):
    """Committed bytes of each blob, without any checkout filter or line-ending conversion."""
    out = _git(repo, 'cat-file', '--batch', stdin=''.join(b + '\n' for b in blobs).encode('ascii'))
    contents, position = [], 0
    for blob in blobs:
        newline = out.index(b'\n', position)
        header = out[position:newline].decode('ascii').split(' ')
        if len(header) != 3 or header[:2] != [blob, 'blob']:
            raise ReleaseError(f'unexpected object while reading blob {blob}: {" ".join(header)}')
        start, size = newline + 1, int(header[2])
        contents.append(out[start:start + size])
        position = start + size + 1
    return contents


def build_artifacts(repo, revision, channel='test',
                    minimum_manager_version=DEFAULT_MINIMUM_MANAGER_VERSION):
    """Return (version, archive bytes, manifest bytes) after verifying them."""
    if channel not in rc.CHANNELS:
        raise ReleaseError(f'unknown channel: {channel!r}')
    commit = resolve_commit(repo, revision)
    selected = list_package_files(repo, commit)
    contents = read_blobs(repo, [blob for _, blob, _ in selected])
    files = {path: (data, executable) for (path, _, executable), data in zip(selected, contents)}
    if 'VERSION' not in files:
        raise ReleaseError(f'commit {commit} has no VERSION file')
    version = rc.read_version(files['VERSION'][0])

    archive = rc.write_zip((path, data, executable) for path, (data, executable) in files.items())
    manifest = {
        'schema_version': rc.SCHEMA_VERSION,
        'product': rc.PRODUCT,
        'version': version,
        'channel': channel,
        'source_commit': commit,
        'release_tag': rc.TAG_PREFIX + version,
        'minimum_manager_version': minimum_manager_version,
        'installation': {'directory_name': rc.INSTALL_DIRECTORY},
        'archive': {'filename': rc.archive_name(version), 'sha256': rc.sha256(archive),
                    'size_bytes': len(archive)},
        # Deliberately empty: a build is not evidence that any configuration was tested.
        'compatibility': {'target': rc.COMPATIBILITY_TARGET, 'tested_configurations': []},
        'files': [{'path': path, 'size_bytes': len(files[path][0]), 'sha256': rc.sha256(files[path][0])}
                  for path in sorted(files)],
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode('ascii')
    verify_bytes(archive, manifest_bytes, rc.archive_name(version))
    return version, archive, manifest_bytes


def _source_tree(repo):
    """Top directory of the working tree, or None for a bare repository."""
    if _git(repo, 'rev-parse', '--is-bare-repository').strip() == b'true':
        return None
    return Path(_git(repo, 'rev-parse', '--show-toplevel').decode('utf-8').strip()).resolve()


def write_artifacts(repo, output_dir, version, archive, manifest):
    output = Path(output_dir).resolve()
    tree = _source_tree(repo)
    if tree and (output == tree or tree in output.parents):
        raise ReleaseError(f'output directory must be outside the source tree: {output}')
    targets = [(output / rc.archive_name(version), archive), (output / rc.manifest_name(version), manifest)]
    existing = [str(path) for path, _ in targets if os.path.lexists(path)]
    if existing:
        raise ReleaseError(f'refusing to overwrite existing artifact(s): {", ".join(existing)}')
    created = []
    try:
        output.mkdir(parents=True, exist_ok=True)
        for path, data in targets:
            with open(path, 'xb') as handle:  # exclusive: never replaces a file created meanwhile
                created.append(path)
                handle.write(data)
    except BaseException as e:
        for path in created:
            path.unlink(missing_ok=True)
        if isinstance(e, OSError):
            raise ReleaseError(f'cannot write artifacts: {e}') from None
        raise
    return [path for path, _ in targets]


def main(argv=None):
    parser = argparse.ArgumentParser(description='Build a Deforum Neo Classic engine release package.')
    parser.add_argument('--revision', required=True, help='commit to package (SHA, tag, branch or HEAD)')
    parser.add_argument('--output-dir', required=True, help='directory outside the source tree')
    parser.add_argument('--repo', default=str(Path(__file__).resolve().parents[2]),
                        help='source repository (default: the one containing this script)')
    parser.add_argument('--channel', choices=rc.CHANNELS, default='test',
                        help='manifest channel (default: test, a nonpublished local package)')
    parser.add_argument('--minimum-manager-version', default=DEFAULT_MINIMUM_MANAGER_VERSION)
    args = parser.parse_args(argv)
    try:
        version, archive, manifest = build_artifacts(
            args.repo, args.revision, args.channel, args.minimum_manager_version)
        paths = write_artifacts(args.repo, args.output_dir, version, archive, manifest)
    except ReleaseError as e:
        print(f'BUILD FAILED: {e}', file=sys.stderr)
        return 1
    info = json.loads(manifest)
    print(f'Built version {version} from {info["source_commit"]} (channel: {args.channel})')
    print(f'  files          {len(info["files"])}')
    print(f'  expanded bytes {sum(f["size_bytes"] for f in info["files"])}')
    print(f'  archive bytes  {len(archive)}')
    print(f'  archive sha256 {info["archive"]["sha256"]}')
    print(f'  manifest sha256 {rc.sha256(manifest)}')
    for path in paths:
        print(f'  wrote {path}')
    if args.channel == 'stable':
        print('Note: the "stable" label publishes nothing and does not mean any release gate has passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
