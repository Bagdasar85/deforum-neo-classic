#!/usr/bin/env python3
"""Validate the update catalog, offline by default, or against GitHub Releases with --online.

Exit codes: 0 valid, 1 invalid, 2 wrong command line, 3 GitHub could not be checked.
"""
import argparse
import os
import re
import sys
from pathlib import Path

import github_releases as gh
import release_common as rc
from release_common import ReleaseError
from verify_release import parse_manifest, verify_bytes

SCHEMA_VERSION = 1
MAX_CATALOG_SIZE = 64 * 1024
MANAGER_TAG_PREFIX = 'manager-v'
ENGINE_FIELDS = ('latest_version', 'release_tag', 'manifest_filename')
MANAGER_FIELDS = ('latest_version', 'minimum_supported_version', 'release_tag', 'download_filename')
_VERSION_RE = re.compile(r'(0|[1-9][0-9]*)\.[0-9]{3}')


def manager_filename(version):
    return f'Neo-Classic-Manager-{version}-win-x64.exe'


def version_key(version):
    """Numeric sort key: 10.000 is newer than 9.999."""
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        raise ReleaseError(f'invalid version (expected N.NNN): {version!r}'[:200])
    major, minor = version.split('.')
    return int(major), int(minor)


def _product(entry, name, fields):
    """None when unreleased; otherwise the entry with every field a string."""
    rc.check_keys(entry, fields, name)
    if all(entry[f] is None for f in fields):
        return None
    wrong = [f for f in fields if not isinstance(entry[f], str)]
    if wrong:
        raise ReleaseError(f'{name}: fields must be all null (no release) or all strings; '
                           f'check {", ".join(wrong)}')
    version_key(entry['latest_version'])
    return entry


def _expect(name, entry, field, expected):
    if entry[field] != expected:
        raise ReleaseError(f'{name}.{field} must be {expected!r}, not {entry[field][:200]!r}')


def parse_catalog(data):
    catalog = rc.load_json_object(data, 'update catalog', MAX_CATALOG_SIZE)
    schema = catalog.get('schema_version')
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ReleaseError(f'unsupported schema_version: {schema!r}'[:200])
    rc.check_keys(catalog, ('schema_version', 'engine', 'manager'), 'update catalog')

    engine = _product(catalog['engine'], 'engine', ENGINE_FIELDS)
    if engine:
        version = engine['latest_version']
        _expect('engine', engine, 'release_tag', rc.TAG_PREFIX + version)
        _expect('engine', engine, 'manifest_filename', rc.manifest_name(version))

    manager = _product(catalog['manager'], 'manager', MANAGER_FIELDS)
    if manager:
        version = manager['latest_version']
        _expect('manager', manager, 'release_tag', MANAGER_TAG_PREFIX + version)
        _expect('manager', manager, 'download_filename', manager_filename(version))
        if version_key(manager['minimum_supported_version']) > version_key(version):
            raise ReleaseError('manager.minimum_supported_version '
                               f'{manager["minimum_supported_version"]} is newer than latest_version {version}')
    return catalog


# --- Online verification -------------------------------------------------------------

class _Problem(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def _published_release(client, tag):
    release = client.release_by_tag(tag)
    if release is None:
        # Only a token with push access can see drafts.
        if client.token and any(r.get('draft') for r in client.releases_for_tag(tag)):
            raise _Problem('draft', f'the release for {tag} is still a draft')
        hint = '' if client.token else ' (a draft is invisible without GITHUB_TOKEN)'
        raise _Problem('missing_release', f'no published release for {tag}; a tag alone is not a release{hint}')
    if release.get('tag_name') != tag:
        raise _Problem('inconsistent', f'GitHub returned tag {release.get("tag_name")!r} for {tag}')
    if release.get('draft') is not False or not release.get('published_at'):
        raise _Problem('draft', f'the release for {tag} is a draft')
    if release.get('prerelease') is not False:
        raise _Problem('prerelease', f'the release for {tag} is marked as a prerelease')
    return release


def _asset(release, name):
    assets = release.get('assets')
    matches = [a for a in assets if isinstance(a, dict) and a.get('name') == name] \
        if isinstance(assets, list) else []
    if len(matches) != 1:
        raise _Problem('missing_asset', f'release has no asset {name}')
    asset = matches[0]
    if asset.get('state') != 'uploaded' or type(asset.get('size')) is not int or asset['size'] <= 0 \
            or type(asset.get('id')) is not int:
        raise _Problem('missing_asset', f'asset {name} is not completely uploaded')
    return asset


def _download(client, asset, limit):
    if asset['size'] > limit:
        raise _Problem('inconsistent', f'asset {asset["name"]} exceeds the size limit')
    data = client.download_asset(asset['id'], limit)
    if len(data) != asset['size']:
        raise gh.GitHubError(f'incomplete download of {asset["name"]}')
    return data


def _check_engine(client, entry):
    version, tag = entry['latest_version'], entry['release_tag']
    release = _published_release(client, tag)
    manifest_asset = _asset(release, entry['manifest_filename'])
    archive_asset = _asset(release, rc.archive_name(version))
    manifest_data = _download(client, manifest_asset, rc.MAX_MANIFEST_SIZE)
    try:
        manifest = parse_manifest(manifest_data)
        if manifest['version'] != version or manifest['channel'] != 'stable':
            raise ReleaseError(f'published manifest is version {manifest["version"]}, '
                               f'channel {manifest["channel"]}; expected {version}, stable')
        verify_bytes(_download(client, archive_asset, rc.MAX_ARCHIVE_SIZE), manifest_data,
                     archive_asset['name'])
    except ReleaseError as e:
        raise _Problem('inconsistent', str(e)) from None
    commit = client.tag_commit(tag)
    if commit != manifest['source_commit']:
        raise _Problem('inconsistent', f'tag {tag} points to {commit}, '
                                       f'the package was built from {manifest["source_commit"]}')
    return f'{tag}: package verified, commit {commit}'


def _check_manager(client, entry):
    release = _published_release(client, entry['release_tag'])
    _asset(release, entry['download_filename'])
    return (f'{entry["release_tag"]}: asset present, content not verified: '
            f'{gh.download_url(entry["release_tag"], entry["download_filename"])}')


def verify_online(catalog, client):
    """[(product, status, detail)]; status is 'no_release' or 'published' when all is well."""
    results = []
    for product, fields, check in (('engine', ENGINE_FIELDS, _check_engine),
                                   ('manager', MANAGER_FIELDS, _check_manager)):
        entry = catalog[product]
        if all(entry[f] is None for f in fields):
            results.append((product, 'no_release', 'nothing advertised, nothing to check'))
            continue
        try:
            results.append((product, 'published', check(client, entry)))
        except _Problem as e:
            results.append((product, e.status, str(e)))
        except gh.GitHubError as e:
            results.append((product, 'unreachable', str(e)))
    return results


def main(argv=None, client=None):
    parser = argparse.ArgumentParser(description='Validate the Deforum Neo Classic update catalog.')
    parser.add_argument('catalog', nargs='?', default=str(Path(__file__).with_name('update.json')))
    parser.add_argument('--online', action='store_true',
                        help='also check advertised releases and assets on GitHub '
                             '(set GITHUB_TOKEN to tell drafts from missing releases)')
    args = parser.parse_args(argv)
    try:
        with open(args.catalog, 'rb') as handle:
            data = handle.read(MAX_CATALOG_SIZE + 1)
        catalog = parse_catalog(data)
    except (OSError, ReleaseError) as e:
        print(f'INVALID: {e}', file=sys.stderr)
        return 1
    for product in ('engine', 'manager'):
        version = catalog[product]['latest_version']
        print(f'{product}: {version or "no stable release"}')
    if not args.online:
        print('OK: catalog is well formed (releases not checked; use --online)')
        return 0

    results = verify_online(catalog, client or gh.GitHub(os.environ.get('GITHUB_TOKEN')))
    for product, status, detail in results:
        print(f'{product}: {status}: {detail}')
    statuses = {status for _, status, _ in results}
    if statuses - {'no_release', 'published', 'unreachable'}:
        print('INVALID: the catalog does not match GitHub', file=sys.stderr)
        return 1
    if 'unreachable' in statuses:
        print('NOT VERIFIED: GitHub could not be checked', file=sys.stderr)
        return 3
    print('OK: catalog matches GitHub')
    return 0


if __name__ == '__main__':
    sys.exit(main())
