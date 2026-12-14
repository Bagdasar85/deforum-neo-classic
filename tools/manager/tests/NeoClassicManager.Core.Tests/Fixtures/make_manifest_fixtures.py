#!/usr/bin/env python3
"""Regenerate the cross-language manifest fixtures with the engine release tooling.

release-tree.json      file contents of a small synthetic engine package
release-manifest.json  the manifest tools/release/build_release.py produces for them
manifest-contract.json text mutations of that manifest, each with the verdict of
                       tools/release/verify_release.parse_manifest

The C# tests require the Manager's parser to reach the same verdicts.
Run with --check to confirm the committed files still match the Python tooling.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / 'release'))

import release_common as rc  # noqa: E402
from build_release import build_artifacts  # noqa: E402
from verify_release import parse_manifest  # noqa: E402


def tree():
    files = {path: f'fixture {path}\n' for path in rc.REQUIRED_FILES}
    files.update({
        'VERSION': '1.039\n',
        'preload.py': 'def preload(parser):\n    parser.add_argument("--deforum-api")\n',
        'scripts/deforum.py': 'from scripts.deforum_extend_paths import deforum_sys_extend\n',
        'scripts/deforum_extend_paths.py': 'def deforum_sys_extend():\n    pass\n',
        'scripts/deforum_helpers/args.py': '# args\n',
        'scripts/deforum_helpers/render.py': '# render\n',
        'scripts/deforum_helpers/settings.py': '# settings\n',
        'scripts/deforum_helpers/run_deforum.py': '# run\n',
        'scripts/deforum_helpers/ui_overview.py': '# overview\n',
    })
    return files


def build(files):
    """(version, archive, manifest) from the real builder."""
    with tempfile.TemporaryDirectory() as repo:
        env = dict(os.environ, GIT_AUTHOR_NAME='fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                   GIT_COMMITTER_NAME='fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid',
                   GIT_AUTHOR_DATE='2000-01-01T00:00:00Z', GIT_COMMITTER_DATE='2000-01-01T00:00:00Z',
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, env=env)

        git('init', '-q')
        git('config', 'core.autocrlf', 'false')
        for path, content in files.items():
            target = Path(repo, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode('ascii'))
        git('add', '-A', '-f')
        git('commit', '-q', '--no-gpg-sign', '-m', 'fixture')
        return build_artifacts(repo, 'HEAD')


def mutations(text):
    """(name, old, new): `new` replaces the first occurrence of `old`; an empty `old` prepends."""
    manifest = json.loads(text)
    first = manifest['files'][0]
    size = f'"size_bytes": {first["size_bytes"]}'
    path = lambda p: f'"path": "{p}"'
    readme = path('README.md')
    args = path('scripts/deforum_helpers/args.py')
    commit = manifest['source_commit']
    cases = [
        ('unchanged', '', ''),
        ('stable channel', '"channel": "test"', '"channel": "stable"'),
        ('unknown channel', '"channel": "test"', '"channel": "beta"'),
        ('schema 2', '"schema_version": 1', '"schema_version": 2'),
        ('schema as float', '"schema_version": 1', '"schema_version": 1.0'),
        ('schema as bool', '"schema_version": 1', '"schema_version": true'),
        ('duplicate key', '"product":', '"product": "deforum-neo-classic",\n  "product":'),
        ('duplicate nested key', '"target":', '"target": "Forge Neo",\n    "target":'),
        ('duplicate key by escape', '"product":', '"pr\\u006fduct": "deforum-neo-classic",\n  "product":'),
        ('unknown key', '"product":', '"extra": 1,\n  "product":'),
        ('unknown nested key', '"target":', '"extra": 1,\n    "target":'),
        ('missing key', '"channel": "test",', ''),
        ('wrong product', '"product": "deforum-neo-classic"', '"product": "deforum"'),
        ('two-digit minor', '"version": "1.039"', '"version": "1.39"'),
        ('numeric version', '"version": "1.039"', '"version": 1.039'),
        ('tag mismatch', '"release_tag": "engine-v1.039"', '"release_tag": "engine-v1.040"'),
        ('short commit', commit, commit[:12]),
        ('uppercase commit', commit, commit.upper()),
        ('sha256 commit', commit, 'a' * 64),
        ('bad manager version', '"minimum_manager_version": "1.001"', '"minimum_manager_version": "1.1"'),
        ('other directory', '"directory_name": "sd-forge-deforum"', '"directory_name": "deforum"'),
        ('other archive name', 'Deforum-Neo-Classic-1.039.zip', 'Deforum-Neo-Classic-1.040.zip'),
        ('bad archive hash', f'"sha256": "{manifest["archive"]["sha256"]}"', '"sha256": "abc"'),
        ('zero archive size', f'"size_bytes": {manifest["archive"]["size_bytes"]}', '"size_bytes": 0'),
        ('huge archive size', f'"size_bytes": {manifest["archive"]["size_bytes"]}', '"size_bytes": 99999999999999999999'),
        ('other target', '"target": "Forge Neo"', '"target": "A1111"'),
        ('tested object', '"tested_configurations": []', '"tested_configurations": [{"forge": "neo"}]'),
        ('tested string', '"tested_configurations": []', '"tested_configurations": ["neo"]'),
        ('bad file hash', first['sha256'], 'G' * 64),
        ('uppercase file hash', first['sha256'], first['sha256'].upper()),
        ('negative file size', size, '"size_bytes": -1'),
        ('exponent file size', size, '"size_bytes": 1e1'),
        ('oversized file', size, '"size_bytes": 33554433'),
        ('NaN', size, '"size_bytes": NaN'),
        ('traversal', args, path('scripts/../args.py')),
        ('absolute path', readme, path('/README.md')),
        ('drive path', readme, path('C:/README.md')),
        ('backslash', args, path('scripts\\\\args.py')),
        ('non-ascii', args, path('scripts/deforum_helpers/\\u0430rgs.py')),
        ('trailing dot', args, path('scripts/deforum_helpers/args.py.')),
        ('trailing space segment', args, path('scripts/deforum_helpers /args.py')),
        ('reserved name', args, path('scripts/deforum_helpers/CON.py')),
        ('reserved with space', args, path('scripts/deforum_helpers/lpt1 .py')),
        ('not reserved', args, path('scripts/deforum_helpers/args2.py')),
        ('case collision', args, path('scripts/Deforum.py')),
        ('directory case collision', args, path('scripts/Deforum_Helpers/args.py')),
        ('file and directory', args, path('scripts/deforum.py/args.py')),
        ('unsorted', readme, path('zzz.md')),
        ('excluded directory', args, path('scripts/deforum_helpers/args.pyc')),
        ('forbidden segment', args, path('scripts/deforum_helpers/tests/args.py')),
        ('unexpected root', readme, path('NOTES.md')),
        ('missing required file', path('style.css'), path('style2.css')),
        ('byte order mark', '', '\ufeff'),
        ('trailing data', '', ''),
        ('leading comment', '', '// comment\n'),
    ]
    return cases


def apply(text, name, old, new):
    if name == 'trailing data':
        return text + '{}'
    if old not in text:
        raise SystemExit(f'{name}: {old!r} is not in the manifest')
    return text.replace(old, new, 1)


def verdict(text):
    try:
        parse_manifest(text.encode('utf-8'))
        return True
    except rc.ReleaseError:
        return False


def generate():
    files = tree()
    manifest = build(files)[2].decode('ascii')
    cases = [{'name': name, 'old': old, 'new': new, 'valid': verdict(apply(manifest, name, old, new))}
             for name, old, new in mutations(manifest)]
    return {
        'release-tree.json': json.dumps(files, indent=2, sort_keys=True) + '\n',
        'release-manifest.json': manifest,
        'manifest-contract.json': json.dumps(cases, indent=1) + '\n',
    }


def comparable(name, text):
    """Compressed bytes depend on the zlib build, so the archive hash and size are not compared."""
    if name != 'release-manifest.json':
        return json.loads(text)
    value = json.loads(text)
    del value['archive']
    return value


def main():
    outputs = generate()
    if '--check' not in sys.argv[1:]:
        for name, text in outputs.items():
            (HERE / name).write_bytes(text.encode('utf-8'))
            print(f'wrote {name}')
        return 0
    stale = []
    for name, text in outputs.items():
        committed = (HERE / name).read_text(encoding='utf-8')
        if name == 'manifest-contract.json':
            strip = lambda t: [(c['name'], c['valid']) for c in json.loads(t)]
            same = strip(committed) == strip(text)
        else:
            same = comparable(name, committed) == comparable(name, text)
        if not same:
            stale.append(name)
    cases = json.loads((HERE / 'manifest-contract.json').read_text(encoding='utf-8'))
    manifest = (HERE / 'release-manifest.json').read_text(encoding='utf-8')
    wrong = [c['name'] for c in cases
             if verdict(apply(manifest, c['name'], c['old'], c['new'])) != c['valid']]
    if stale or wrong:
        print(f'STALE: files {stale}, verdicts {wrong}')
        return 1
    print(f'OK: fixtures match the Python tooling ({len(cases)} cases)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
