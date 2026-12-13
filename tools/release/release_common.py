"""Rules shared by the engine release builder and verifier. Standard library only."""
import hashlib
import io
import json
import re
import stat
import zipfile

SCHEMA_VERSION = 1
PRODUCT = 'deforum-neo-classic'
ARTIFACT_PREFIX = 'Deforum-Neo-Classic'
TAG_PREFIX = 'engine-v'
INSTALL_DIRECTORY = 'sd-forge-deforum'
COMPATIBILITY_TARGET = 'Forge Neo'
CHANNELS = ('test', 'stable')

# Resource limits. The engine package is currently about 280 files / 10 MB expanded.
MAX_ENTRIES = 2000
MAX_FILE_SIZE = 32 * 1024 * 1024
MAX_TOTAL_SIZE = 64 * 1024 * 1024
MAX_ARCHIVE_SIZE = 32 * 1024 * 1024
MAX_MANIFEST_SIZE = 2 * 1024 * 1024
MAX_PATH_LENGTH = 200

# --- Package policy -------------------------------------------------------------------
INCLUDED_DIRS = ('scripts', 'javascript', 'assets', 'docs')
INCLUDED_FILES = (
    'install.py', 'preload.py', 'requirements.txt', 'requirements-wan.txt', 'style.css',
    'VERSION', 'README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
)
# Root entries that are known and deliberately left out. Any other root entry stops the build.
EXCLUDED_ROOTS = (
    '.github', '.vscode', '.gitignore', '.gitattributes', 'tests', 'tools',
    'pytest.ini', 'requirements-dev.txt', 'CONTRIBUTING.md',
)
# Development tests living inside an included directory. Listed one by one on purpose: some
# modules named *_test.py under scripts/ are imported at runtime and must be shipped.
EXCLUDED_FILES = ('scripts/deforum_helpers/parseq_adapter_test.py',)
# Never expected inside an included directory; their appearance means the layout changed.
FORBIDDEN_SEGMENTS = ('.git', '.github', '.vscode', 'tests', 'testdata')

REQUIRED_FILES = INCLUDED_FILES + (
    'scripts/deforum.py',
    'scripts/default_settings.txt',
    'scripts/deforum_helpers/forge_memory_compat.py',
    'scripts/deforum_helpers/114763196.jpg',
    'scripts/deforum_helpers/src/clipseg/LICENSE',
    'scripts/deforum_helpers/src/clipseg/weights/rd64-uni.pth',
    'javascript/deforum.js',
    'javascript/deforum-hints.js',
    'assets/neo-classic-overview.png',
    'docs/README.md',
)

_VERSION_RE = re.compile(r'[0-9]+\.[0-9]{3}')
_RESERVED_NAMES = frozenset(
    ['CON', 'PRN', 'AUX', 'NUL', 'CLOCK$', 'CONIN$', 'CONOUT$']
    + [f'{p}{n}' for p in ('COM', 'LPT') for n in range(10)])


class ReleaseError(Exception):
    """A build or verification failure with a message meant for the operator."""


def load_json_object(data, what, limit):
    """Strict JSON: bounded UTF-8, an object, no duplicate keys, no NaN or Infinity."""
    if len(data) > limit:
        raise ReleaseError(f'{what} exceeds the size limit of {limit} bytes')

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ReleaseError(f'{what} contains a duplicate JSON key')
        return result

    def constant(name):
        raise ReleaseError(f'{what} contains the non-JSON value {name}')

    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, RecursionError) as e:
        raise ReleaseError(f'{what} is not valid UTF-8 JSON: {e}') from None
    if not isinstance(value, dict):
        raise ReleaseError(f'{what} must be a JSON object')
    return value


def check_keys(value, expected, where):
    """`value` must be an object with exactly the expected fields."""
    if not isinstance(value, dict):
        raise ReleaseError(f'{where} must be an object')
    missing = sorted(set(expected) - value.keys())
    unknown = sorted(value.keys() - set(expected))
    if missing:
        raise ReleaseError(f'{where} is missing field(s): {", ".join(missing)}')
    if unknown:
        raise ReleaseError(f'{where} has unknown field(s): {", ".join(unknown)[:200]}')


def is_version(value):
    return isinstance(value, str) and _VERSION_RE.fullmatch(value) is not None


def read_version(data):
    try:
        version = data.decode('utf-8-sig').strip()
    except UnicodeDecodeError:
        raise ReleaseError('VERSION is not valid UTF-8') from None
    if not is_version(version):
        raise ReleaseError(f'VERSION is not in the N.NNN format: {version[:40]!r}')
    return version


def archive_name(version):
    return f'{ARTIFACT_PREFIX}-{version}.zip'


def manifest_name(version):
    return f'{ARTIFACT_PREFIX}-{version}.manifest.json'


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def is_excluded(path):
    """True for tracked files that the package deliberately leaves out."""
    segments = path.split('/')
    if segments[0] in EXCLUDED_ROOTS or path in EXCLUDED_FILES:
        return True
    return '__pycache__' in segments or path.lower().endswith(('.pyc', '.pyo', '.pyi'))


def policy_violation(path):
    """Why `path` may not be part of a package, or None if it may."""
    segments = path.split('/')
    root = segments[0]
    if is_excluded(path):
        return 'development or cache file'
    if len(segments) == 1:
        if root not in INCLUDED_FILES:
            return 'unexpected root entry'
    elif root not in INCLUDED_DIRS:
        return 'unexpected root directory'
    if any(s.lower() in FORBIDDEN_SEGMENTS for s in segments):
        return 'development directory inside an included directory'
    return None


def check_path(path):
    """Reject names that are unsafe or ambiguous when extracted on Windows."""
    def bad(reason):
        raise ReleaseError(f'unsafe path {path[:240]!r}: {reason}')

    if not path:
        bad('empty name')
    if len(path) > MAX_PATH_LENGTH:
        bad(f'longer than {MAX_PATH_LENGTH} characters')
    if any(not ' ' <= c <= '~' for c in path):
        bad('only printable ASCII is supported')
    if '\\' in path:
        bad('backslash (UNC or Windows separator)')
    if ':' in path:
        bad('colon (drive letter or alternate data stream)')
    if any(c in '<>"|?*' for c in path):
        bad('character not allowed in Windows file names')
    if path.startswith('/'):
        bad('absolute path')
    for segment in path.split('/'):
        if segment in ('', '.', '..'):
            bad('empty, "." or ".." segment')
        if segment.endswith(('.', ' ')):
            bad('segment ends with a dot or space')
        if segment.split('.')[0].rstrip(' ').upper() in _RESERVED_NAMES:
            bad('reserved Windows device name')


def check_path_set(paths):
    """Validate every name, then reject duplicates, case collisions and file/directory clashes."""
    files, directories = {}, {}
    for path in paths:
        check_path(path)
        key = path.lower()
        if key in files:
            kind = 'duplicate entry' if files[key] == path else 'case-insensitive collision'
            raise ReleaseError(f'{kind}: {files[key]!r} and {path!r}')
        files[key] = path
        segments = path.split('/')
        for i in range(1, len(segments)):
            parent = '/'.join(segments[:i])
            seen = directories.setdefault(parent.lower(), parent)
            if seen != parent:
                raise ReleaseError(f'case-insensitive directory collision: {seen!r} and {parent!r}')
    for key in files.keys() & directories.keys():
        raise ReleaseError(f'file/directory conflict: {files[key]!r}')


def write_zip(entries, compresslevel=9):
    """Deterministic ZIP bytes from (path, data, executable) tuples."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for path, data, executable in sorted(entries, key=lambda e: e[0]):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3  # fixed, otherwise it depends on the build OS
            info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=compresslevel)
    return buffer.getvalue()
