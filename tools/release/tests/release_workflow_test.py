"""Tests for the release workflow: its Python steps and the structure of its YAML file."""
import io
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_release  # noqa: E402
import github_releases as gh  # noqa: E402
import release_common as rc  # noqa: E402
import release_workflow as rw  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402
from release_common import ReleaseError  # noqa: E402
from release_tooling_test import Fixture  # noqa: E402

WORKFLOW = Path(__file__).resolve().parents[3] / '.github' / 'workflows' / 'build-engine-release.yml'
TAG = 'engine-v1.234'


class StepTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.fixture = Fixture(self.temp)
        self.commit = self.fixture.git('rev-parse', 'HEAD')

    def env(self, **values):
        env = {'SOURCE_DIR': str(self.fixture.repo), 'MODE': 'build-only', 'SOURCE_REVISION': self.commit,
               'RELEASE_TAG': '', 'GITHUB_REF': 'refs/heads/classic-baseline',
               'GITHUB_OUTPUT': str(self.temp / 'output'), 'GITHUB_STEP_SUMMARY': str(self.temp / 'summary')}
        env.update(values)
        return env

    def quietly(self, step, *args):
        with redirect_stdout(io.StringIO()):
            step(*args)

    def outputs(self):
        return dict(line.split('=', 1) for line in (self.temp / 'output').read_text().splitlines())

    # --- prepare ---------------------------------------------------------------------

    def test_prepare_build_only_resolves_and_checks_out_the_exact_commit(self):
        self.fixture.write('VERSION', b'1.235\n')
        self.fixture.commit()
        self.quietly(rw.prepare, self.env(SOURCE_REVISION=self.commit[:8]))
        self.assertEqual(self.outputs(), {'commit': self.commit, 'version': '1.234', 'channel': 'test'})
        self.assertEqual(self.fixture.git('rev-parse', 'HEAD'), self.commit)
        self.assertEqual(self.fixture.git('tag'), '')

    def test_prepare_rejects_bad_requests(self):
        self.fixture.git('branch', 'cafecafe')
        for pattern, values in (
                ('unknown mode', {'MODE': 'publish'}),
                ('commit SHA', {'SOURCE_REVISION': 'classic-baseline'}),
                ('commit SHA', {'SOURCE_REVISION': 'HEAD'}),
                ('names a ref', {'SOURCE_REVISION': 'cafecafe'}),
                ('only used in draft', {'RELEASE_TAG': TAG}),
                ('does not exist', {'MODE': 'draft-release', 'RELEASE_TAG': TAG}),
                ('must be dispatched', {'MODE': 'draft-release', 'RELEASE_TAG': TAG,
                                        'GITHUB_REF': 'refs/pull/1/merge'}),
                ('must be engine-v1.234', {'MODE': 'draft-release', 'RELEASE_TAG': 'engine-v1.235'})):
            with self.subTest(values=values), self.assertRaisesRegex(ReleaseError, pattern):
                rw.prepare(self.env(**values))
        self.assertFalse((self.temp / 'output').exists())

    def test_prepare_draft_requires_the_tag_on_the_exact_commit(self):
        self.fixture.write('docs/README.md', b'later\n')
        later = self.fixture.commit()
        self.fixture.git('tag', '-a', TAG, '-m', 'annotated', later)
        request = {'MODE': 'draft-release', 'RELEASE_TAG': TAG}
        with self.assertRaisesRegex(ReleaseError, 'points to'):
            rw.prepare(self.env(**request))
        self.quietly(rw.prepare, self.env(SOURCE_REVISION=later, **request))
        self.assertEqual(self.outputs()['channel'], 'stable')

    # --- report and draft ------------------------------------------------------------

    def package(self, channel='stable'):
        version, archive, manifest = build_release.build_artifacts(self.fixture.repo, self.commit, channel)
        directory = self.temp / f'package-{channel}'
        build_release.write_artifacts(self.fixture.repo, directory, version, archive, manifest)
        return directory, rc.sha256(archive)

    def draft_env(self, **values):
        directory, digest = self.package()
        return self.env(RELEASE_TAG=TAG, COMMIT=self.commit, PACKAGE_DIR=str(directory),
                        EXPECTED_SHA256=digest, **values)

    def test_report_records_environment_and_hash(self):
        directory, digest = self.package('test')
        self.quietly(rw.report, self.env(PACKAGE_DIR=str(directory), VERSION='1.234'))
        summary = (self.temp / 'summary').read_text()
        for text in (self.commit, digest, '| Python |', '| zlib |', '| Engine VERSION | 1.234 |'):
            self.assertIn(text, summary)
        self.assertEqual(self.outputs(), {'archive_sha256': digest})

    def run_draft(self, fake, env):
        self.quietly(rw.draft, env, gh.GitHub('token', transport=fake))

    def test_draft_is_created_with_both_assets_and_stays_a_draft(self):
        fake = FakeGitHub(tags={TAG: self.commit})
        self.run_draft(fake, self.draft_env())
        (release,) = fake.releases
        self.assertTrue(release['draft'])
        self.assertIsNone(release['published_at'])
        self.assertEqual(sorted(a['name'] for a in release['assets']),
                         sorted([rc.archive_name('1.234'), rc.manifest_name('1.234')]))
        self.assertEqual([(p['draft'], p['tag_name'], p['target_commitish']) for p in fake.payloads],
                         [(True, TAG, self.commit)])
        self.assertEqual({m for m, *_ in fake.requests}, {'GET', 'POST'})

    def test_existing_releases_are_never_overwritten(self):
        env = self.draft_env()
        for draft, pattern in ((False, 'already published'), (True, 'draft release .* already exists')):
            with self.subTest(draft=draft):
                fake = FakeGitHub(tags={TAG: self.commit})
                fake.add_release(TAG, {rc.archive_name('1.234'): b'original'}, draft=draft)
                before = repr(fake.releases)
                with self.assertRaisesRegex(ReleaseError, pattern):
                    self.run_draft(fake, env)
                self.assertEqual(repr(fake.releases), before)
                self.assertEqual({m for m, *_ in fake.requests}, {'GET'})

    def test_draft_refuses_wrong_tag_package_or_hash(self):
        env = self.draft_env()
        test_package, _ = self.package('test')
        for pattern, fake_tags, changes in (
                ('missing on GitHub', {}, {}),
                ('missing on GitHub', {TAG: 'b' * 40}, {}),
                ('differs from the one', {TAG: self.commit}, {'EXPECTED_SHA256': '0' * 64}),
                ('not the stable build', {TAG: self.commit}, {'PACKAGE_DIR': str(test_package)}),
                ('not the stable build', {TAG: 'b' * 40}, {'COMMIT': 'b' * 40}),
                ('not an engine release tag', {}, {'RELEASE_TAG': 'manager-v1.234'})):
            with self.subTest(pattern=pattern, changes=list(changes)):
                fake = FakeGitHub(tags=fake_tags)
                with self.assertRaisesRegex(ReleaseError, pattern):
                    self.run_draft(fake, dict(env, **changes))
                self.assertEqual(fake.releases, [])

    def test_failed_upload_leaves_an_unpublished_draft_and_blocks_a_blind_retry(self):
        env = self.draft_env()
        fake = FakeGitHub(tags={TAG: self.commit})
        fake.fail_upload_of = rc.manifest_name('1.234')
        with self.assertRaisesRegex(ReleaseError, 'incomplete draft'):
            self.run_draft(fake, env)
        self.assertTrue(fake.release(TAG)['draft'])
        fake.fail_upload_of = None
        with self.assertRaisesRegex(ReleaseError, 'already exists'):
            self.run_draft(fake, env)
        self.assertEqual(len(fake.releases), 1)


def block(text, key, indent=0):
    """Lines nested under `key:` at the given indentation."""
    match = re.search(rf'^{" " * indent}{key}:[^\n]*\n((?:(?:{" " * (indent + 1)}[^\n]*)?\n)*)',
                      text + '\n', re.MULTILINE)
    assert match, f'no {key!r} block'
    return match[1]


class WorkflowFileTest(unittest.TestCase):
    def setUp(self):
        raw = WORKFLOW.read_text(encoding='utf-8')
        self.text = '\n'.join(line for line in raw.split('\n') if not line.lstrip().startswith('#'))
        jobs = block(self.text, 'jobs')
        self.build, self.draft = block(jobs, 'build', 2), block(jobs, 'draft', 2)

    def test_manual_trigger_only_and_build_only_by_default(self):
        triggers = block(self.text, 'on')
        self.assertEqual(re.findall(r'^  (\w+):', triggers, re.MULTILINE), ['workflow_dispatch'])
        mode = block(triggers, 'mode', 6)
        self.assertIn('default: build-only', mode)
        self.assertEqual(re.findall(r'- (\S+)', mode), list(rw.MODES))

    def test_least_privilege(self):
        self.assertEqual(block(self.text, 'permissions').strip(), 'contents: read')
        self.assertEqual(block(self.build, 'permissions', 4).strip(), 'contents: read')
        self.assertEqual(block(self.draft, 'permissions', 4).strip(), 'contents: write')
        self.assertEqual(self.text.count(': write'), 1)
        for forbidden in ('secrets.', 'GITHUB_TOKEN', 'github.token', 'release_workflow.py draft'):
            self.assertNotIn(forbidden, self.build)
        self.assertNotIn('secrets.', self.draft)
        self.assertIn("if: inputs.mode == 'draft-release' && github.ref == 'refs/heads/classic-baseline'",
                      self.draft)
        self.assertNotIn('path: source', self.draft)  # the packaged revision stays out of this job
        self.assertEqual(self.text.count('persist-credentials: false'), self.text.count('actions/checkout@'))

    def test_no_publication_tagging_catalog_or_pushing(self):
        for forbidden in ('update.json', 'git push', 'git tag', 'gh release', 'gh api', 'curl ',
                          'draft: false', '--publish'):
            self.assertNotIn(forbidden, self.text)

    def test_inputs_never_reach_a_shell_line(self):
        for line in self.text.split('\n'):
            if '${{ inputs.' in line:
                self.assertRegex(line, r'^\s+([A-Z_]+|group|name): ')
        for run in re.findall(r'run:(?: >-)?((?:.*\n?)(?:          [^\n]*\n?)*)', self.text):
            self.assertNotIn('${{', run)

    def test_pinned_actions_and_exact_python(self):
        uses = re.findall(r'uses: (\S+)', self.text)
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r'^actions/[a-z-]+@[0-9a-f]{40}$')
        self.assertRegex(self.text, r"PYTHON_VERSION: '3\.13\.\d+'")
        self.assertNotIn('latest', self.text)


if __name__ == '__main__':
    unittest.main()
