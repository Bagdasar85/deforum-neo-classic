"""Tests for the update catalog validator and online verification (mocked GitHub)."""
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import github_releases as gh  # noqa: E402
import release_common as rc  # noqa: E402
import validate_update_catalog as uc  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402
from release_common import ReleaseError  # noqa: E402
from release_tooling_test import pack  # noqa: E402

NO_ENGINE = dict.fromkeys(uc.ENGINE_FIELDS)
NO_MANAGER = dict.fromkeys(uc.MANAGER_FIELDS)
ENGINE = {'latest_version': '1.234', 'release_tag': 'engine-v1.234',
          'manifest_filename': 'Deforum-Neo-Classic-1.234.manifest.json'}
MANAGER = {'latest_version': '1.002', 'minimum_supported_version': '1.001', 'release_tag': 'manager-v1.002',
           'download_filename': 'Neo-Classic-Manager-1.002-win-x64.exe'}
COMMIT = 'a' * 40  # source_commit used by pack()


def catalog(engine=None, manager=None, **changes):
    value = {'schema_version': 1, 'engine': engine or NO_ENGINE, 'manager': manager or NO_MANAGER}
    value.update(changes)
    return value


def parse(value):
    return uc.parse_catalog(value if isinstance(value, bytes) else json.dumps(value).encode())


class CatalogTest(unittest.TestCase):
    def rejects(self, pattern, value):
        with self.assertRaisesRegex(ReleaseError, pattern):
            parse(value)

    def test_every_availability_combination(self):
        for engine, manager in ((None, None), (ENGINE, None), (None, MANAGER), (ENGINE, MANAGER)):
            with self.subTest(engine=bool(engine), manager=bool(manager)):
                parse(catalog(engine, manager))

    def test_repository_catalog_is_valid(self):
        parse((Path(uc.__file__).with_name('update.json')).read_bytes())

    def test_partial_null_and_wrong_types(self):
        for product, full, empty in (('engine', ENGINE, NO_ENGINE), ('manager', MANAGER, NO_MANAGER)):
            for field in full:
                for entry in (dict(full, **{field: None}), dict(empty, **{field: full[field]})):
                    with self.subTest(product=product, field=field):
                        self.rejects('all null', catalog(**{product: entry}))
                with self.subTest(product=product, wrong_type=field):
                    self.rejects('all null', catalog(**{product: dict(full, **{field: 1.234})}))
                with self.subTest(product=product, absent=field):
                    self.rejects('missing field',
                                 catalog(**{product: {k: v for k, v in full.items() if k != field}}))
            self.rejects('unknown field', catalog(**{product: dict(full, url='https://example.invalid')}))
            for value in (None, [], 'x'):
                self.rejects('must be an object', dict(catalog(), **{product: value}))

    def test_tags_filenames_and_unsafe_paths(self):
        for tag in ('v1.234', 'engine-v1.235', 'manager-v1.234', 'refs/tags/engine-v1.234', ''):
            self.rejects('release_tag', catalog(dict(ENGINE, release_tag=tag)))
        for tag in ('manager-v1.001', 'engine-v1.002'):
            self.rejects('release_tag', catalog(manager=dict(MANAGER, release_tag=tag)))
        names = ['other.json', '../' + ENGINE['manifest_filename'], 'C:\\x.exe', '/etc/x',
                 'https://example.invalid/x.exe', 'Neo-Classic-Manager-1.002-win-x64.exe/..', 'CON']
        for name in names:
            with self.subTest(name=name):
                self.rejects('manifest_filename', catalog(dict(ENGINE, manifest_filename=name)))
                self.rejects('download_filename', catalog(manager=dict(MANAGER, download_filename=name)))

    def test_versions(self):
        for version in ('1.2', '1.0000', '01.000', 'v1.000', '1.000 ', '1,000', '\u0661.000', ''):
            with self.subTest(version=version):
                self.rejects('invalid version', catalog(dict(ENGINE, latest_version=version)))
                self.rejects('invalid version',
                             catalog(manager=dict(MANAGER, minimum_supported_version=version)))

    def test_versions_compare_numerically(self):
        order = ['0.999', '1.009', '1.010', '1.100', '2.000', '9.999', '10.000']
        self.assertEqual(sorted(reversed(order), key=uc.version_key), order)
        big = {'latest_version': '10.000', 'release_tag': 'manager-v10.000',
               'download_filename': uc.manager_filename('10.000')}
        parse(catalog(manager=dict(big, minimum_supported_version='9.999')))  # lexically "greater"
        parse(catalog(manager=dict(big, minimum_supported_version='10.000')))
        self.rejects('newer than latest', catalog(manager=dict(MANAGER, minimum_supported_version='1.003')))
        self.rejects('newer than latest', catalog(manager=dict(MANAGER, minimum_supported_version='10.000')))

    def test_document_level_errors(self):
        for version in (2, 0, '1', True, 1.0, None):
            self.rejects('unsupported schema_version', catalog(schema_version=version))
        self.rejects('unknown field', catalog(download_base='https://example.invalid'))
        self.rejects('duplicate JSON key', b'{"schema_version":1,"schema_version":1}')
        self.rejects('duplicate JSON key',
                     json.dumps(catalog()).replace('"release_tag": null', '"release_tag": null,'
                                                   '"release_tag": null', 1).encode())
        self.rejects('size limit', json.dumps(catalog()).encode() + b' ' * uc.MAX_CATALOG_SIZE)
        for data in (b'', b'[]', b'\xff', b'{', b'{"schema_version":NaN}'):
            self.rejects('', data)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'update.json'
            for data, expected in ((json.dumps(catalog(ENGINE)), 0), ('{}', 1)):
                path.write_text(data)
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(uc.main([str(path)]), expected)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(uc.main([str(path) + '.absent']), 1)


def published(commit=COMMIT, channel='stable'):
    """A fake GitHub holding a correct published engine and Manager release."""
    fake = FakeGitHub(tags={'engine-v1.234': commit, 'manager-v1.002': commit})
    archive, manifest = pack(manifest_changes={'channel': channel})
    fake.add_release('engine-v1.234', {rc.archive_name('1.234'): archive,
                                       rc.manifest_name('1.234'): json.dumps(manifest).encode()})
    fake.add_release('manager-v1.002', {MANAGER['download_filename']: b'MZ fake'})
    return fake


class OnlineTest(unittest.TestCase):
    def check(self, fake, token=None, value=None):
        client = gh.GitHub(token, transport=fake)
        results = uc.verify_online(parse(value or catalog(ENGINE, MANAGER)), client)
        self.assertEqual({m for m, *_ in fake.requests}, {'GET'} if fake.requests else set())
        return {product: (status, detail) for product, status, detail in results}

    def status(self, fake, product='engine', **options):
        return self.check(fake, **options)[product][0]

    def test_published_releases_pass(self):
        results = self.check(published())
        self.assertEqual({k: v[0] for k, v in results.items()},
                         {'engine': 'published', 'manager': 'published'}, results)

    def test_empty_catalog_needs_no_network(self):
        fake = FakeGitHub()
        self.assertEqual(self.status(fake, value=catalog()), 'no_release')
        self.assertEqual(fake.requests, [])

    def test_draft_is_rejected(self):
        fake = published()
        fake.release('engine-v1.234')['draft'] = True
        self.assertEqual(self.status(fake, token='t'), 'draft')
        # Anonymously GitHub hides drafts, so it can only be reported as missing.
        self.assertEqual(self.status(fake), 'missing_release')

    def test_prerelease_and_tag_without_release(self):
        fake = published()
        fake.release('manager-v1.002')['prerelease'] = True
        self.assertEqual(self.status(fake, 'manager'), 'prerelease')
        fake.releases = []
        self.assertEqual(self.status(fake), 'missing_release')  # the tags still exist

    def test_missing_or_unfinished_asset(self):
        for name in (rc.archive_name('1.234'), rc.manifest_name('1.234')):
            fake = published()
            release = fake.release('engine-v1.234')
            release['assets'] = [a for a in release['assets'] if a['name'] != name]
            self.assertEqual(self.status(fake), 'missing_asset')
        fake = published()
        fake.release('manager-v1.002')['assets'][0]['state'] = 'starter'
        self.assertEqual(self.status(fake, 'manager'), 'missing_asset')

    def test_wrong_tag_channel_commit_or_content(self):
        fake = published()
        fake.tag_override = 'engine-v9.999'
        self.assertEqual(self.status(fake), 'inconsistent')
        self.assertEqual(self.status(published(channel='test')), 'inconsistent')
        self.assertEqual(self.status(published(commit='b' * 40)), 'inconsistent')
        fake = published()
        asset = fake.release('engine-v1.234')['assets'][0]
        fake.blobs[asset['id']] = bytes(asset['size'])
        self.assertEqual(self.status(fake), 'inconsistent')

    def test_network_and_api_failures(self):
        for failure in ('network', 500, 403, 'garbage'):
            with self.subTest(failure=failure):
                fake = published()
                fake.failure = failure
                self.assertEqual(self.status(fake), 'unreachable')

    def test_cli_online_exit_codes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'update.json'
            path.write_text(json.dumps(catalog(ENGINE, MANAGER)))
            broken, offline = published(), published()
            broken.releases = []
            offline.failure = 'network'
            for fake, expected in ((published(), 0), (broken, 1), (offline, 3)):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = uc.main([str(path), '--online'], client=gh.GitHub(transport=fake))
                self.assertEqual(code, expected)

    def test_download_urls_are_fixed_to_the_official_repository(self):
        self.assertEqual(gh.download_url('manager-v1.002', MANAGER['download_filename']),
                         'https://github.com/Bagdasar85/deforum-neo-classic/releases/download/'
                         'manager-v1.002/Neo-Classic-Manager-1.002-win-x64.exe')
        source = Path(gh.__file__).read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'/latest|[\'"](PATCH|DELETE|PUT)[\'"]', source))


if __name__ == '__main__':
    unittest.main()
