"""Tests for the release builder and verifier. Standard library only; needs Git.

    python -m unittest discover -s tools/release/tests -p "*_test.py"
"""
import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build_release  # noqa: E402
import release_common as rc  # noqa: E402
import verify_release  # noqa: E402
from release_common import ReleaseError  # noqa: E402

DEV_FILES = (
    'tools/release/build_release.py', 'tools/manager/src/Program.cs', 'tools/deployment/Deploy.ps1',
    'tests/a_test.py', 'tests/testdata/clip.mp4', '.github/workflows/ci.yml', '.vscode/settings.json',
    '.gitignore', 'pytest.ini', 'requirements-dev.txt', 'CONTRIBUTING.md',
    'scripts/deforum_helpers/parseq_adapter_test.py', 'scripts/__pycache__/x.cpython-310.pyc',
    'scripts/stub.pyi',
)


def synthetic_files():
    files = {path: f'content of {path}\n'.encode() for path in rc.REQUIRED_FILES}
    files['VERSION'] = b'1.234\n'
    files['scripts/deforum_helpers/src/zoedepth/data/diml_indoor_test.py'] = b'# runtime module\n'
    files['scripts/deforum_helpers/binary.pth'] = bytes(range(256)) * 16
    return files


class Fixture:
    """A small committed repository shaped like the engine repository."""

    def __init__(self, root):
        self.root = Path(root)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        for path, data in synthetic_files().items():
            self.write(path, data)
        for path in DEV_FILES:
            self.write(path, b'dev\n')
        self.commit()

    def git(self, *args, stdin=None):
        return subprocess.run(
            ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
             '-c', 'commit.gpgsign=false', '-c', 'core.autocrlf=false',
             '-c', f'core.hooksPath={self.root / "no-hooks"}', *args],
            check=True, capture_output=True, input=stdin).stdout.decode().strip()

    def write(self, path, data):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def commit(self):
        self.git('add', '-A', '-f')
        self.git('commit', '-q', '-m', 'fixture')
        return self.git('rev-parse', 'HEAD')


class BuilderTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.fixture = Fixture(self.temp)
        self.repo = self.fixture.repo

    def build(self, revision='HEAD', **options):
        return build_release.build_artifacts(self.repo, revision, **options)

    def names(self, archive):
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            return {name: z.read(name) for name in z.namelist()}

    def cli(self, main, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_build_from_commit_has_exactly_the_runtime_files(self):
        version, archive, _ = self.build()
        self.assertEqual(version, '1.234')
        self.assertEqual(self.names(archive), synthetic_files())

    def test_dirty_and_untracked_files_are_ignored_and_tree_is_untouched(self):
        clean = self.build()
        self.fixture.write('install.py', b'locally modified\n')
        self.fixture.write('scripts/untracked.py', b'untracked\n')
        self.fixture.write('local_settings.txt', b'untracked root file\n')
        (self.repo / 'style.css').unlink()
        before = self.fixture.git('status', '--porcelain', '--untracked-files=all')
        self.assertEqual(self.build(), clean)
        self.assertEqual(self.fixture.git('status', '--porcelain', '--untracked-files=all'), before)

    def test_committed_bytes_are_preserved_despite_autocrlf(self):
        self.fixture.write('style.css', b'a\r\nb\n\x00\r')
        self.fixture.commit()
        self.fixture.git('config', 'core.autocrlf', 'true')
        self.assertEqual(self.names(self.build()[1])['style.css'], b'a\r\nb\n\x00\r')

    def test_version_and_commit_come_from_the_selected_revision(self):
        first = self.fixture.git('rev-parse', 'HEAD')
        self.fixture.write('VERSION', b'1.235\n')
        second = self.fixture.commit()
        for revision, commit, version in ((first, first, '1.234'), ('HEAD', second, '1.235'),
                                          (first[:10], first, '1.234')):
            built, archive, manifest = self.build(revision)
            manifest = json.loads(manifest)
            self.assertEqual((built, manifest['version'], manifest['source_commit']), (version, version, commit))
            self.assertEqual(manifest['release_tag'], f'engine-v{version}')
            self.assertEqual(self.names(archive)['VERSION'], f'{version}\n'.encode())

    def test_repeated_builds_are_identical(self):
        self.assertEqual(self.build(), self.build())
        manifest = json.loads(self.build()[2])
        self.assertEqual(manifest['channel'], 'test')
        self.assertEqual(manifest['compatibility']['tested_configurations'], [])
        self.assertNotIn(str(self.temp.name), self.build()[2].decode())

    def test_cli_round_trip_and_existing_artifacts_are_kept(self):
        out = self.temp / 'out'
        argv = ['--repo', str(self.repo), '--revision', 'HEAD', '--output-dir', str(out)]
        self.assertEqual(self.cli(build_release.main, argv)[0], 0)
        archive, manifest = out / rc.archive_name('1.234'), out / rc.manifest_name('1.234')
        code, stdout, _ = self.cli(verify_release.main, [str(archive), str(manifest)])
        self.assertEqual(code, 0, stdout)

        for survivor in (archive, manifest):  # either artifact alone blocks the build
            for path in (archive, manifest):
                path.unlink(missing_ok=True)
            survivor.write_bytes(b'keep me')
            code, _, stderr = self.cli(build_release.main, argv)
            self.assertEqual(code, 1)
            self.assertIn('refusing to overwrite', stderr)
            self.assertEqual(survivor.read_bytes(), b'keep me')
            self.assertEqual(list(out.iterdir()), [survivor])

    def test_output_inside_source_tree_is_refused(self):
        for target in (self.repo, self.repo / 'dist'):
            code, _, stderr = self.cli(build_release.main, [
                '--repo', str(self.repo), '--revision', 'HEAD', '--output-dir', str(target)])
            self.assertEqual(code, 1)
            self.assertIn('outside the source tree', stderr)
        self.assertFalse((self.repo / 'dist').exists())

    def test_unexpected_layout_stops_the_build(self):
        for path in ('models/new.safetensors', 'update.json', 'scripts/tests/new_case.py',
                     '.deforum-deploy.json'):
            with self.subTest(path=path):
                self.fixture.write(path, b'new\n')
                self.fixture.commit()
                with self.assertRaisesRegex(ReleaseError, 'layout changed'):
                    self.build()
                self.fixture.git('reset', '-q', '--hard', 'HEAD~1')

    def test_symlink_and_submodule_entries_are_rejected(self):
        head = self.fixture.git('rev-parse', 'HEAD')
        link = self.fixture.git('hash-object', '-w', '--stdin', stdin=b'../outside')
        for mode, oid in (('120000', link), ('160000', head)):
            with self.subTest(mode=mode):
                self.fixture.git('update-index', '--add', '--cacheinfo', f'{mode},{oid},scripts/entry')
                self.fixture.git('commit', '-q', '-m', mode)
                with self.assertRaisesRegex(ReleaseError, 'unsupported Git entry'):
                    self.build()
                self.fixture.git('reset', '-q', head)

    def test_bad_revision_and_bad_version_file(self):
        for revision in ('no-such-revision', '--output=x'):
            with self.assertRaises(ReleaseError):
                self.build(revision)
        self.fixture.write('VERSION', b'1.2\n')
        self.fixture.commit()
        with self.assertRaisesRegex(ReleaseError, 'VERSION'):
            self.build()


def pack(files=None, manifest_changes=None, entries=None):
    """A matching (archive, manifest) pair, bypassing the builder and its policy checks."""
    files = synthetic_files() if files is None else files
    archive = rc.write_zip(entries or [(p, d, False) for p, d in files.items()])
    manifest = {
        'schema_version': 1, 'product': rc.PRODUCT, 'version': '1.234', 'channel': 'test',
        'source_commit': 'a' * 40, 'release_tag': 'engine-v1.234', 'minimum_manager_version': '1.001',
        'installation': {'directory_name': 'sd-forge-deforum'},
        'archive': {'filename': rc.archive_name('1.234'), 'sha256': rc.sha256(archive),
                    'size_bytes': len(archive)},
        'compatibility': {'target': 'Forge Neo', 'tested_configurations': []},
        'files': [{'path': p, 'size_bytes': len(files[p]), 'sha256': rc.sha256(files[p])}
                  for p in sorted(files)],
    }
    manifest.update(manifest_changes or {})
    return archive, manifest


def repoint(archive, manifest):
    """Make the manifest's archive hash and size agree with altered archive bytes."""
    manifest['archive'].update(sha256=rc.sha256(archive), size_bytes=len(archive))
    return archive, manifest


class VerifierTest(unittest.TestCase):
    def verify(self, archive, manifest, filename=None):
        data = manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode()
        return verify_release.verify_bytes(archive, data, filename or rc.archive_name('1.234'))

    def rejects(self, pattern, archive, manifest, filename=None):
        with self.assertRaisesRegex(ReleaseError, pattern):
            self.verify(archive, manifest, filename)

    def zip_with(self, extra_name, data=b'x', adjust=None):
        """The valid package plus one hand-made entry that the manifest also does not list."""
        buffer = io.BytesIO(pack()[0])
        with zipfile.ZipFile(buffer, 'a') as z, warnings.catch_warnings():
            warnings.simplefilter('ignore')  # zipfile warns about duplicate names
            info = zipfile.ZipInfo(extra_name, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            if adjust:
                adjust(info)
            z.writestr(info, data)
        return repoint(buffer.getvalue(), pack()[1])

    def test_valid_package(self):
        self.assertEqual(self.verify(*pack())['version'], '1.234')

    def test_modified_archive(self):
        archive, manifest = pack()
        altered = bytearray(archive)
        altered[100] ^= 1
        self.rejects('archive SHA-256', bytes(altered), manifest)
        self.rejects('archive size', archive + b'\0', manifest)
        self.rejects('named', archive, manifest, 'other.zip')

        files = synthetic_files()
        files['install.py'] = b'X' * len(files['install.py'])
        changed, _ = pack(files)
        self.rejects("SHA-256 mismatch: 'install.py'", *repoint(changed, pack()[1]))

    def test_data_outside_the_zip_records(self):
        archive = pack()[0]
        for altered in (b'MZ prefix' + archive, archive + b'trailer', archive[:-1]):
            self.rejects('ZIP', *repoint(altered, pack()[1]))

    def test_missing_and_unexpected_files(self):
        files = synthetic_files()
        del files['scripts/deforum_helpers/binary.pth']
        self.rejects('manifest file.*not in the archive', *repoint(pack(files)[0], pack()[1]))
        self.rejects('not in the manifest', *self.zip_with('scripts/extra.py'))
        files = synthetic_files()
        del files['LICENSE']
        self.rejects('required file', *pack(files))
        for path in ('tools/manager/a.cs', 'tests/a.py', 'scripts/__pycache__/a.pyc', 'evil.py',
                     'scripts/deforum_helpers/parseq_adapter_test.py'):
            files = dict(synthetic_files(), **{path: b'x'})
            self.rejects('not allowed in the package', *pack(files))

    def test_invalid_manifest(self):
        valid = pack()[1]
        cases = [
            ('schema_version', 2), ('schema_version', True), ('product', 'other'), ('version', 1.234),
            ('channel', 'beta'), ('source_commit', 'abc123'), ('release_tag', 'v1.234'),
            ('minimum_manager_version', None), ('installation', {'directory_name': 'deforum'}),
            ('archive', dict(valid['archive'], sha256='A' * 64)),
            ('archive', dict(valid['archive'], size_bytes='10')),
            ('archive', dict(valid['archive'], filename='../x.zip')),
            ('compatibility', {'target': 'Forge Neo'}), ('files', []), ('files', {}),
            ('files', list(reversed(valid['files']))),
            ('files', [dict(valid['files'][0], sha256='zz')] + valid['files'][1:]),
            ('files', [dict(valid['files'][0], size_bytes=-1)] + valid['files'][1:]),
            ('files', [dict(valid['files'][0], extra=1)] + valid['files'][1:]),
            ('approved', True),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=str(value)[:60]):
                archive, manifest = pack(manifest_changes={field: value})
                with self.assertRaises(ReleaseError):
                    self.verify(archive, manifest)
        archive, manifest = pack()
        for field in list(manifest):
            with self.subTest(missing=field):
                self.rejects('', archive, {k: v for k, v in manifest.items() if k != field})
        for data in (b'not json', b'[]', b'\xff', b'{"a":1,"a":2}', b'{"schema_version":NaN}', b'[' * 100000):
            with self.subTest(data=data[:30]):
                self.rejects('', archive, data)

    def test_version_mismatch(self):
        files = synthetic_files()
        files['VERSION'] = b'1.999\n'
        self.rejects('VERSION inside the archive', *pack(files))

    def test_unsafe_paths_and_windows_aliases(self):
        names = ['/abs.py', '//server/share/a', '../up.py', 'scripts/../../up.py', 'scripts/./a',
                 'scripts//a', 'C:/a.py', 'C:a.py', 'scripts/a.py:stream', 'scripts/CON', 'scripts/nul.txt',
                 'scripts/Com1 .py', 'scripts/trail.', 'scripts/trail ', 'scripts./a', 'scripts/a\tb',
                 'scripts/a?b', 'scripts/é.py', 'scripts/' + 'a' * 300]
        for name in names:
            with self.subTest(name=name[:40]):
                self.rejects('unsafe path', *self.zip_with(name))
                files = dict(synthetic_files(), **{name: b'x'})
                self.rejects('unsafe path', *pack(files))

    def test_backslash_and_nul_in_raw_zip_names(self):
        # zipfile rewrites these while writing and reading, so patch the bytes directly.
        for raw in (b'scripts\\evil', b'scripts/ev\0l'):
            archive, manifest = self.zip_with('scripts/evil')
            self.rejects('unsafe path', *repoint(archive.replace(b'scripts/evil', raw), manifest))

    def test_duplicates_collisions_and_file_directory_conflicts(self):
        for name, pattern in (('install.py', 'duplicate'), ('Install.py', 'case-insensitive'),
                              ('Scripts/other.py', 'directory collision'),
                              ('scripts/deforum.py/child', 'file/directory conflict'),
                              ('scripts/deforum_helpers', 'file/directory conflict')):
            with self.subTest(name=name):
                self.rejects(pattern, *self.zip_with(name))
                if name != 'install.py':
                    self.rejects(pattern, *pack(dict(synthetic_files(), **{name: b'x'})))

    def test_unsupported_entry_types(self):
        def mode(value):
            return lambda i: setattr(i, 'external_attr', value)

        def listed(adjust, pattern):
            """Listed in the manifest, so only the entry type is wrong."""
            files = dict(synthetic_files(), **{'scripts/zz': b'x'})
            buffer = io.BytesIO(pack()[0])
            with zipfile.ZipFile(buffer, 'a') as z:
                info = zipfile.ZipInfo('scripts/zz', date_time=(1980, 1, 1, 0, 0, 0))
                adjust(info)
                z.writestr(info, b'x')
            manifest = pack(files)[1]
            self.rejects(pattern, *repoint(buffer.getvalue(), manifest))

        listed(mode((stat.S_IFLNK | 0o777) << 16), 'symbolic link')
        listed(mode((stat.S_IFIFO | 0o644) << 16), 'special entry')
        listed(mode((stat.S_IFCHR | 0o644) << 16), 'special entry')
        listed(mode(0x400), 'reparse-point')
        listed(lambda i: setattr(i, 'compress_type', zipfile.ZIP_BZIP2), 'compression method')
        listed(lambda i: setattr(i, 'extra', b'\x75\x78\x00\x00'), 'extra fields')
        self.rejects('not in the manifest|unsafe path', *self.zip_with('scripts/dir/'))

    def test_understated_expanded_size(self):
        archive, manifest = pack()
        path = 'scripts/deforum_helpers/binary.pth'
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            info = z.getinfo(path)
        # Declare 10 bytes everywhere while the compressed stream still holds 4096.
        altered = archive.replace(info.file_size.to_bytes(4, 'little') + len(path).to_bytes(2, 'little'),
                                  (10).to_bytes(4, 'little') + len(path).to_bytes(2, 'little'))
        central = altered.rindex(path.encode()) - 46
        altered = altered[:central + 24] + (10).to_bytes(4, 'little') + altered[central + 28:]
        for entry in manifest['files']:
            if entry['path'] == path:
                entry['size_bytes'] = 10
        self.rejects('compressed data does not match', *repoint(altered, manifest))

    def test_resource_limits(self):
        archive, manifest = pack()
        for limit, value in (('MAX_ENTRIES', 3), ('MAX_FILE_SIZE', 100), ('MAX_TOTAL_SIZE', 1000),
                             ('MAX_ARCHIVE_SIZE', 100), ('MAX_MANIFEST_SIZE', 100), ('MAX_PATH_LENGTH', 20)):
            with self.subTest(limit=limit), patch.object(rc, limit, value):
                self.rejects('limit|longer than', archive, manifest)
        # The entry count is checked on the ZIP itself, not only on the manifest.
        with patch.object(rc, 'MAX_ENTRIES', len(manifest['files'])):
            self.rejects('archive exceeds the limit', *self.zip_with('scripts/one_too_many'))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as temp:
            archive, manifest = pack()
            archive_path = Path(temp) / rc.archive_name('1.234')
            manifest_path = Path(temp) / rc.manifest_name('1.234')
            archive_path.write_bytes(archive[:-5])
            manifest_path.write_text(json.dumps(manifest))
            for argv in ([str(archive_path), str(manifest_path)],
                         [str(archive_path) + '.absent', str(manifest_path)]):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(verify_release.main(argv), 1)
                self.assertIn('VERIFICATION FAILED', err.getvalue())


if __name__ == '__main__':
    unittest.main()
