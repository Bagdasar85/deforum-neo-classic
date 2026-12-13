#!/usr/bin/env python3
"""Steps of .github/workflows/build-engine-release.yml.

Every input arrives as an environment variable, never through shell interpolation.
"""
import json
import os
import re
import sys
import zlib
from pathlib import Path

import github_releases as gh
import release_common as rc
from build_release import _git, resolve_commit
from release_common import ReleaseError
from verify_release import verify_files

MODES = ('build-only', 'draft-release')
RELEASE_BRANCH_REF = 'refs/heads/classic-baseline'


def _output(env, **values):
    with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as handle:
        for key, value in values.items():
            handle.write(f'{key}={value}\n')


def prepare(env):
    """Validate the request, resolve the revision and check it out."""
    mode, revision, tag = env['MODE'], env['SOURCE_REVISION'].strip(), env.get('RELEASE_TAG', '').strip()
    repo = env['SOURCE_DIR']
    if mode not in MODES:
        raise ReleaseError(f'unknown mode: {mode!r}')
    if not re.fullmatch(r'[0-9a-fA-F]{7,40}', revision):
        raise ReleaseError('source_revision must be a commit SHA (7 to 40 hex characters)')
    commit = resolve_commit(repo, revision)
    if not commit.startswith(revision.lower()):
        raise ReleaseError(f'{revision!r} names a ref, not a commit SHA')
    version = rc.read_version(_git(repo, 'cat-file', 'blob', f'{commit}:VERSION'))

    if mode == 'build-only':
        if tag:
            raise ReleaseError('release_tag is only used in draft-release mode; leave it empty')
    else:
        if env.get('GITHUB_REF') != RELEASE_BRANCH_REF:
            raise ReleaseError(f'draft-release must be dispatched from {RELEASE_BRANCH_REF}')
        if tag != rc.TAG_PREFIX + version:
            raise ReleaseError(f'release_tag must be {rc.TAG_PREFIX + version} for VERSION {version}, '
                               f'not {tag!r}')
        try:
            tagged = resolve_commit(repo, f'refs/tags/{tag}')
        except ReleaseError:
            raise ReleaseError(f'tag {tag} does not exist. Creating it is a separate, '
                               'authorized step; this workflow never creates tags') from None
        if tagged != commit:
            raise ReleaseError(f'tag {tag} points to {tagged}, not to {commit}')

    _git(repo, 'checkout', '--quiet', '--detach', commit)
    channel = 'test' if mode == 'build-only' else 'stable'
    _output(env, commit=commit, version=version, channel=channel)
    print(f'{mode}: VERSION {version} at {commit} (channel {channel})')


def report(env):
    """Record what was built, and with what, in the job summary."""
    package, version = Path(env['PACKAGE_DIR']), env['VERSION']
    manifest = verify_files(package / rc.archive_name(version), package / rc.manifest_name(version))
    archive = manifest['archive']
    rows = [
        ('Engine VERSION', manifest['version']),
        ('Channel', manifest['channel']),
        ('Source commit', manifest['source_commit']),
        ('Tooling commit', env.get('GITHUB_SHA', 'unknown')),
        ('Files', len(manifest['files'])),
        ('Archive size (bytes)', archive['size_bytes']),
        ('Archive SHA-256', archive['sha256']),
        ('Python', sys.version.split()[0]),
        ('zlib', zlib.ZLIB_RUNTIME_VERSION),
    ]
    text = '| Item | Value |\n|---|---|\n' + ''.join(f'| {k} | {v} |\n' for k, v in rows)
    with open(env['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
        handle.write(f'## Engine package\n\n{text}\nIntegrity check only; not a release approval.\n')
    print(text)
    _output(env, archive_sha256=archive['sha256'])


def draft(env, client=None):
    """Create a draft release for an existing tag and attach the verified package."""
    client = client or gh.GitHub(env['GITHUB_TOKEN'])
    tag, commit, package = env['RELEASE_TAG'].strip(), env['COMMIT'], Path(env['PACKAGE_DIR'])
    version = tag[len(rc.TAG_PREFIX):]
    if not tag.startswith(rc.TAG_PREFIX) or not rc.is_version(version):
        raise ReleaseError(f'not an engine release tag: {tag!r}')
    names = [rc.archive_name(version), rc.manifest_name(version)]
    manifest = verify_files(package / names[0], package / names[1])
    if (manifest['channel'], manifest['version'], manifest['source_commit']) != ('stable', version, commit):
        raise ReleaseError('the package is not the stable build of this tag and commit')
    if manifest['archive']['sha256'] != env['EXPECTED_SHA256']:
        raise ReleaseError('the package differs from the one the build job verified')
    files = [(name, (package / name).read_bytes()) for name in names]

    if client.tag_commit(tag) != commit:
        raise ReleaseError(f'tag {tag} is missing on GitHub or no longer points to {commit}')
    existing = client.releases_for_tag(tag)
    published = client.release_by_tag(tag)
    if published or any(r.get('draft') is False for r in existing):
        raise ReleaseError(f'a release for {tag} is already published; published releases and their '
                           'assets are never replaced. Ship a correction under a new VERSION')
    if existing:
        raise ReleaseError(f'a draft release for {tag} already exists. Inspect it and delete it '
                           'by hand before preparing a new one')

    body = (f'Deforum Neo Classic engine {version}\n\n'
            f'Source commit: {commit}\n'
            f'{names[0]} SHA-256: {manifest["archive"]["sha256"]}\n')
    release = client.create_draft_release(tag, commit, f'Deforum Neo Classic {version}', body)
    try:
        if release.get('draft') is not True or release.get('tag_name') != tag:
            raise ReleaseError('GitHub did not return the requested draft')
        for name, data in files:
            asset = client.upload_asset(release['id'], name, data)
            _check_uploaded(asset, name, data)
        final = client.release_by_id(release['id'])
        if final.get('draft') is not True:
            raise ReleaseError('the release is no longer a draft')
        if sorted(a.get('name') for a in final.get('assets', [])) != sorted(names):
            raise ReleaseError('the draft does not hold exactly the two expected assets')
    except (ReleaseError, gh.GitHubError) as e:
        raise ReleaseError(f'{e}\nAn incomplete draft (id {release.get("id")}) is left for inspection. '
                           'Delete it by hand before retrying; nothing was published') from None

    summary = (f'## Draft release prepared\n\n{release.get("html_url", tag)}\n\n'
               'Not published. Publication and the catalog update are separate Owner actions.\n')
    if env.get('GITHUB_STEP_SUMMARY'):
        with open(env['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
            handle.write(summary)
    print(summary)


def _check_uploaded(asset, name, data):
    digest = asset.get('digest')
    if (asset.get('name') != name or asset.get('state') != 'uploaded' or asset.get('size') != len(data)
            or digest not in (None, 'sha256:' + rc.sha256(data))):
        raise ReleaseError(f'upload of {name} does not match the local file: '
                           f'{json.dumps({k: asset.get(k) for k in ("name", "state", "size", "digest")})}')


def main(argv=None):
    steps = {'prepare': prepare, 'report': report, 'draft': draft}
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in steps:
        print(f'usage: release_workflow.py {{{"|".join(steps)}}}', file=sys.stderr)
        return 2
    try:
        steps[argv[0]](os.environ)
    except (ReleaseError, gh.GitHubError) as e:
        print(f'::error::{argv[0]} failed', file=sys.stderr)
        print(f'FAILED: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
