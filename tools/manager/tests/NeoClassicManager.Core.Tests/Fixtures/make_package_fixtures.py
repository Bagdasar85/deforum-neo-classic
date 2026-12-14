#!/usr/bin/env python3
"""Regenerate the cross-language archive and update catalog fixtures.

archive-contract.json  a package from tools/release/build_release.py and byte edits of it, each with the
                       verdict of tools/release/verify_release.verify_bytes
catalog-contract.json  update catalogs with the verdict of validate_update_catalog.parse_catalog

The C# tests require the Manager to reach the same verdicts. A case with a "csharp" member is a deliberate
difference, explained in STRICTER below; the Manager is never more lenient.
Run with --check to confirm that the Python tooling still gives the recorded verdicts for the committed bytes.
"""
import base64
import difflib
import json
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / 'release'))
sys.path.insert(0, str(HERE))

import release_common as rc  # noqa: E402
from make_manifest_fixtures import build, tree  # noqa: E402
from validate_update_catalog import parse_catalog  # noqa: E402
from verify_release import verify_bytes  # noqa: E402

NAME = 'Deforum-Neo-Classic-1.039.zip'

# Accepted by the Python verifier, refused by the Manager. The release builder writes none of these.
STRICTER = {
    'name length past the directory': 'the Manager requires the directory records to fill the directory exactly',
    'entry disk number': 'the Manager also rejects a non-zero disk number on a single entry',
}


# --- A ZIP writer that can be told to lie ----------------------------------------------

def deflate(data, level=9):
    compressor = zlib.compressobj(level, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush()


def unterminated(data):
    """A stream that yields all the data but never says it has ended."""
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush(zlib.Z_SYNC_FLUSH)


class Entry:
    def __init__(self, name, data, method=8, level=9):
        self.name = name.encode('utf-8')
        self.method, self.flags, self.crc = method, 0, zlib.crc32(data)
        self.packed = deflate(data, level) if method == 8 else data
        self.size, self.csize = len(data), None
        self.version, self.made_by, self.system, self.disk = 20, 20, 3, 0
        self.attr = 0o100644 << 16
        self.extra = self.comment = self.local_extra = b''
        self.name_length = None
        self.local = {}

    def fields(self):
        return dict(name=self.name, version=self.version, flags=self.flags, method=self.method, crc=self.crc,
                    csize=len(self.packed) if self.csize is None else self.csize, size=self.size)

    def local_record(self):
        f = self.fields()
        f.update(self.local)
        return struct.pack('<4s5H3L2H', b'PK\x03\x04', f['version'], f['flags'], f['method'], 0, 33, f['crc'],
                           f['csize'], f['size'], len(f['name']), len(self.local_extra)) \
            + f['name'] + self.local_extra + self.packed

    def central_record(self, offset):
        f = self.fields()
        return struct.pack('<4s4B4H3L5H2L', b'PK\x01\x02', self.made_by, self.system, f['version'], 0,
                           f['flags'], f['method'], 0, 33, f['crc'], f['csize'], f['size'],
                           len(f['name']) if self.name_length is None else self.name_length,
                           len(self.extra), len(self.comment), self.disk, 0, self.attr, offset) \
            + f['name'] + self.extra + self.comment


def write(entries, *, prefix=b'', adjust_prefix=False, between=b'', hidden_at=None, central_order=None,
          before_end=b'', offsets=None, end=None, comment=b''):
    body = prefix if adjust_prefix else b''
    starts = []
    for index, entry in enumerate(entries):
        if index == hidden_at:
            body += between
        starts.append(len(body))
        body += entry.local_record()
    for index, offset in (offsets or {}).items():
        starts[index] = offset
    order = central_order or range(len(entries))
    directory = b''.join(entries[i].central_record(starts[i]) for i in order)
    fields = dict(disk=0, cd_disk=0, disk_entries=len(entries), entries=len(entries), size=len(directory),
                  offset=len(body))
    fields.update(end or {})
    record = struct.pack('<4s4H2LH', b'PK\x05\x06', *fields.values(), len(comment)) + comment
    return (b'' if adjust_prefix else prefix) + body + directory + before_end + record


def with_data_before_directory(entries):
    archive = write(entries)
    end = len(archive) - 22
    _, offset = struct.unpack_from('<2L', archive, end + 12)
    moved = bytearray(archive[:offset] + b'\0' * 8 + archive[offset:])
    struct.pack_into('<L', moved, len(moved) - 6, offset + 8)
    return bytes(moved)


# --- Archive cases ---------------------------------------------------------------------

def base_files():
    files = {path: text.encode('ascii') for path, text in tree().items()}
    # Long enough for back-references and a stream worth truncating.
    files['scripts/deforum_helpers/render.py'] = b''.join(b'# line %d of the renderer\n' % (i % 97)
                                                          for i in range(400))
    return files


def manifest_for(base_manifest, archive, files=None):
    manifest = json.loads(base_manifest)
    if files is not None:
        manifest['files'] = [{'path': p, 'size_bytes': len(d), 'sha256': rc.sha256(d)}
                             for p, d in sorted(files.items())]
    manifest['archive'].update(sha256=rc.sha256(archive), size_bytes=len(archive))
    return (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode('ascii')


def archive_cases():
    """(name, archive, manifest, file name). The manifest agrees with the archive's hash unless stated."""
    files = base_files()
    _, archive, manifest = build({p: d.decode('ascii') for p, d in files.items()})
    paths = sorted(files)
    render = paths.index('scripts/deforum_helpers/render.py')

    def entries(changed=None, **options):
        content = dict(files, **(changed or {}))
        return [Entry(p, content[p], **options) for p in sorted(content)]

    def listed(name, zip_bytes, content=None):
        return name, zip_bytes, manifest_for(manifest, zip_bytes, content), NAME

    def edit(name, values, index=1, content=None):
        all_entries = entries()
        for key, value in values.items():
            setattr(all_entries[index], key, value)
        return listed(name, write(all_entries), content)

    plain = write(entries())

    yield 'built by the release builder', archive, manifest, NAME
    yield listed('rebuilt', plain)
    yield listed('compression level 1', write(entries(level=1)))
    yield listed('deflate level 0', write(entries(level=0)))
    yield listed('stored entries', write(entries(method=0)))
    yield listed('directory in another order', write(entries(), central_order=list(range(len(paths)))[::-1]))
    yield edit('deflate option bits', {'flags': 6})
    yield edit('executable mode', {'attr': 0o100755 << 16})
    yield edit('no unix mode', {'attr': 0})
    yield edit('dos read-only and archive bits', {'attr': (0o100644 << 16) | 0x21})
    yield edit('other creator system', {'system': 0, 'made_by': 63})
    yield edit('local version differs', {'local': {'version': 45}})

    sync = zlib.compressobj(9, zlib.DEFLATED, -15)
    flushed = sync.compress(files[paths[render]]) + sync.flush(zlib.Z_SYNC_FLUSH) + sync.flush()
    yield edit('sync flush blocks', {'packed': flushed}, index=render)

    # Outer identity: these keep the original manifest.
    flipped = bytearray(archive)
    flipped[100] ^= 1
    yield 'wrong archive sha256', bytes(flipped), manifest, NAME
    yield 'wrong archive size', archive + b'\0', manifest, NAME
    yield 'wrong archive name', archive, manifest, 'package.zip'

    some = entries()
    del some[2]
    yield listed('missing entry', write(some))
    yield listed('extra entry', write(entries() + [Entry('scripts/extra.py', b'x')]))
    yield listed('modified content', write(entries({paths[1]: b'X' * len(files[paths[1]])})))
    yield edit('incorrect crc', {'crc': 1})

    for field, value in (('crc', 1), ('flags', 2), ('method', 0), ('size', 1), ('csize', 1),
                         ('name', b'x' * len(paths[1]))):
        yield edit(f'local header {field} differs', {'local': {field: value}})
    yield edit('local extra field', {'local_extra': b'\0\0\0\0'})
    yield edit('central extra field', {'extra': b'\x75\x78\x00\x00'})
    yield edit('entry comment', {'comment': b'c'})
    yield listed('archive comment', write(entries(), comment=b'hello'))
    yield listed('prefix', write(entries(), prefix=b'MZ'))
    yield listed('prefix with adjusted offsets', write(entries(), prefix=b'MZ', adjust_prefix=True))
    yield listed('trailing bytes', plain + b'trailer')
    yield listed('truncated end record', plain[:-1])
    yield listed('gap between records', write(entries(), between=b'\0' * 8, hidden_at=3))
    yield listed('unlisted record', write(entries(), between=Entry('hidden.py', b'x').local_record(), hidden_at=3))
    yield listed('unlisted data before the directory', with_data_before_directory(entries()))
    yield listed('data before the end record', write(entries(), before_end=b'\0' * 4))
    first = len(entries()[0].local_record())
    yield listed('overlapping entries', write(entries(), offsets={2: first}))
    yield listed('offset outside the archive', write(entries(), offsets={2: 0x7FFFFFFF}))
    yield listed('wrong directory offset', write(entries(), end={'offset': 0}))
    yield listed('wrong directory size', write(entries(), end={'size': 1}))
    for label, count in (('too high', len(paths) + 1), ('too low', len(paths) - 1), ('over the limit', 2001)):
        yield listed(f'entry count {label}', write(entries(), end={'entries': count, 'disk_entries': count}))
    yield listed('multi-disk', write(entries(), end={'disk': 1}))
    yield listed('split entry counts', write(entries(), end={'disk_entries': 1}))
    yield listed('zip64 locator', write(entries(), before_end=struct.pack('<4sLQL', b'PK\x06\x07', 0, 0, 1)))
    yield edit('unsupported extract version', {'version': 64})
    yield edit('highest extract version', {'version': 63})
    yield edit('entry disk number', {'disk': 1})
    yield edit('name length past the directory', {'name_length': len(paths[-1]) + 5}, index=len(paths) - 1)

    for label, attr in (('symbolic link', 0o120777 << 16), ('fifo', 0o010644 << 16),
                        ('character device', 0o020644 << 16), ('directory mode', 0o040755 << 16),
                        ('dos directory', 0x10), ('dos volume label', 0x08), ('reparse point', 0x400)):
        yield edit(label, {'attr': attr})
    for label, flags in (('encrypted', 1), ('data descriptor', 8), ('utf-8 name flag', 0x800),
                         ('strong encryption', 0x40)):
        yield edit(label, {'flags': flags})
    yield edit('bzip2 method', {'method': 12})
    yield edit('deflate64 method', {'method': 9})

    for label, bad in (('traversal', 'scripts/../x.py'), ('absolute path', '/x.py'), ('unc path', '//host/share/x'),
                       ('drive path', 'C:/x.py'), ('backslash', 'scripts\\x.py'), ('stream', 'scripts/a.py:s'),
                       ('reserved name', 'scripts/CON.py'), ('trailing dot', 'scripts/x.'),
                       ('trailing space', 'scripts/x '), ('control character', 'scripts/a\tb'),
                       ('nul character', 'scripts/a\0b'), ('non-ascii', 'scripts/\u00e9.py'),
                       ('directory entry', 'scripts/dir/'), ('duplicate', paths[2]),
                       ('case collision', paths[2].swapcase()), ('directory case collision', 'Scripts/new.py'),
                       ('file and directory', 'scripts/deforum.py/child'), ('long name', 'scripts/' + 'a' * 200)):
        yield listed(f'name: {label}', write(entries() + [Entry(bad, b'x')]))

    # DEFLATE: the headers agree with the altered stream, so only the stream check can tell.
    content = files[paths[render]]
    packed = deflate(content)
    for label, data in (('truncated by one byte', packed[:-1]), ('truncated in half', packed[:len(packed) // 2]),
                        ('empty', b''), ('trailing bytes', packed + b'junk'), ('one trailing zero', packed + b'\0'),
                        ('second stream', packed + packed), ('no final block', unterminated(content)),
                        ('reserved block type', b'\x07' + packed[1:])):
        yield edit(f'deflate {label}', {'packed': data}, index=render)
    yield edit('deflate distance too far back', {'packed': b'\x03\x02\x00', 'size': 3}, index=render)
    yield edit('stored sizes differ', {'method': 0, 'packed': files[paths[1]] + b'x'})

    for label, size in (('understated', 10), ('understated by one', len(content) - 1),
                        ('overstated', len(content) + 1)):
        # Every declaration, the manifest included, claims the wrong size.
        all_entries = entries()
        all_entries[render].size = size
        all_entries[render].crc = zlib.crc32(content[:size])
        declared = content[:size] if size < len(content) else content + b'\0'
        yield listed(f'expanded size {label}', write(all_entries), dict(files, **{paths[render]: declared}))

    for label, data in (('empty file', deflate(b'')), ('empty file without a stream', b''),
                        ('empty file with trailing byte', deflate(b'') + b'\0'),
                        ('empty file unterminated', b'\x02\x00')):
        all_entries = entries({paths[1]: b''})
        all_entries[1].packed = data
        yield listed(label, write(all_entries), dict(files, **{paths[1]: b''}))

    for label, text in (('other version', b'1.040\n'), ('version with bom and spaces', b'\xef\xbb\xbf 1.039 \r\n'),
                        ('version with separator character', b'1.039\x1c'),
                        ('version with two boms', b'\xef\xbb\xbf' * 2 + b'1.039'),
                        ('version not utf-8', b'1.039\xff'),
                        ('version with zero width space', '1.039\u200b'.encode('utf-8'))):
        yield listed(label, write(entries({'VERSION': text})), dict(files, VERSION=text))


# --- Catalog cases ---------------------------------------------------------------------

def catalog(engine='1.044', manager='1.002', minimum='1.001'):
    return {
        'schema_version': 1,
        'engine': {'latest_version': engine, 'release_tag': engine and f'engine-v{engine}',
                   'manifest_filename': engine and f'Deforum-Neo-Classic-{engine}.manifest.json'},
        'manager': {'latest_version': manager, 'minimum_supported_version': manager and minimum,
                    'release_tag': manager and f'manager-v{manager}',
                    'download_filename': manager and f'Neo-Classic-Manager-{manager}-win-x64.exe'},
    }


def catalog_cases():
    def text(value=None, **changes):
        value = value or catalog()
        for path, new in changes.items():
            product, field = path.split('__')
            value[product][field] = new
        return json.dumps(value, indent=1)

    yield 'committed update.json', (HERE.parents[3] / 'release' / 'update.json').read_text(encoding='utf-8')
    yield 'no releases', text(catalog(None, None))
    yield 'engine only', text(catalog(manager=None))
    yield 'manager only', text(catalog(engine=None))
    yield 'both', text()
    yield 'two-digit major', text(catalog('10.000', '12.345', '9.999'))
    yield 'zero major', text(catalog('0.001', None))
    yield 'leading zero', text(catalog('01.044', None))
    yield 'leading zero minimum', text(catalog(minimum='01.001'))
    yield 'two-digit minor', text(catalog('1.44', None))
    yield 'numeric version', text(engine__latest_version=1.044)
    yield 'version with space', text(catalog('1.044 ', None))
    yield 'non-ascii digit', text(catalog('\u0661.044', None))
    yield 'partial engine null', text(engine__release_tag=None)
    yield 'partial manager null', text(manager__minimum_supported_version=None)
    yield 'only version null', text(engine__latest_version=None)
    yield 'wrong engine tag', text(engine__release_tag='v1.044')
    yield 'other engine tag', text(engine__release_tag='engine-v1.045')
    yield 'wrong manifest name', text(engine__manifest_filename='../x.json')
    yield 'manifest url', text(engine__manifest_filename='https://example.com/m.json')
    yield 'wrong manager tag', text(manager__release_tag='manager-v9.999')
    yield 'unsafe download name', text(manager__download_filename='..\\evil.exe')
    yield 'minimum newer than latest', text(manager__minimum_supported_version='1.003')
    yield 'minimum equals latest', text(manager__minimum_supported_version='1.002')
    valid = text()
    tag = '"release_tag": "engine-v1.044"'
    schema = '"schema_version": 1'
    yield 'schema 2', valid.replace(schema, '"schema_version": 2')
    yield 'schema 2 with new fields', '{"schema_version": 2, "products": []}'
    yield 'schema as float', valid.replace(schema, '"schema_version": 1.0')
    yield 'schema as text', valid.replace(schema, '"schema_version": "1"')
    yield 'schema as bool', valid.replace(schema, '"schema_version": true')
    yield 'schema missing', valid.replace(schema + ',', '')
    yield 'duplicate key', valid.replace(schema, f'{schema}, {schema}')
    yield 'duplicate nested key', valid.replace(tag, f'{tag}, {tag}')
    yield 'unknown key', valid.replace(schema, f'{schema}, "extra": 1')
    yield 'unknown nested key', valid.replace(tag, f'{tag}, "url": "x"')
    yield 'missing product', json.dumps({'schema_version': 1, 'engine': catalog()['engine']})
    yield 'product not an object', json.dumps(dict(catalog(), engine=None))
    yield 'root array', '[]'
    yield 'empty', ''
    yield 'trailing data', valid + '{}'
    yield 'trailing comma', valid.replace(schema + ',', schema + ',,')
    yield 'comment', '// c\n' + valid
    yield 'byte order mark', '\ufeff' + valid
    yield 'not a number', valid.replace(schema, '"schema_version": NaN')
    yield 'unpaired surrogate', valid.replace('engine-v1.044', '\\ud800')


# --- Storage ---------------------------------------------------------------------------

def edits(base, data):
    """[offset in base, bytes replaced, base64 of the replacement], in ascending order."""
    matcher = difflib.SequenceMatcher(None, base, data, autojunk=False)
    return [[i1, i2 - i1, base64.b64encode(data[j1:j2]).decode('ascii')]
            for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != 'equal']


def apply(base, changes):
    result, position = b'', 0
    for offset, length, replacement in changes:
        result += base[position:offset] + base64.b64decode(replacement)
        position = offset + length
    return result + base[position:]


def verdict(function, *args):
    try:
        function(*args)
        return True, None
    except rc.ReleaseError as e:
        return False, str(e)[:120]


def generate():
    cases = list(archive_cases())
    base_archive, base_manifest = cases[0][1], cases[0][2]
    result = []
    for name, archive, manifest, file_name in cases:
        valid, reason = verdict(verify_bytes, archive, manifest, file_name)
        case = {'name': name, 'valid': valid, 'fileName': file_name,
                'archive': edits(base_archive, archive), 'manifest': edits(base_manifest, manifest)}
        if reason:
            case['python'] = reason
        if name in STRICTER:
            case['csharp'] = False
            case['difference'] = STRICTER[name]
        assert apply(base_archive, case['archive']) == archive
        assert apply(base_manifest, case['manifest']) == manifest
        result.append(case)
    catalogs = [{'name': name, 'text': text, 'valid': verdict(parse_catalog, text.encode('utf-8'))[0]}
                for name, text in catalog_cases()]
    return {
        'archive-contract.json': {'archive': base64.b64encode(base_archive).decode('ascii'),
                                  'manifest': base_manifest.decode('ascii'), 'cases': result},
        'catalog-contract.json': catalogs,
    }


def check():
    contract = json.loads((HERE / 'archive-contract.json').read_text(encoding='utf-8'))
    archive = base64.b64decode(contract['archive'])
    manifest = contract['manifest'].encode('ascii')
    wrong = [c['name'] for c in contract['cases']
             if verdict(verify_bytes, apply(archive, c['archive']), apply(manifest, c['manifest']),
                        c['fileName'])[0] != c['valid']]
    catalogs = json.loads((HERE / 'catalog-contract.json').read_text(encoding='utf-8'))
    wrong += [c['name'] for c in catalogs
              if verdict(parse_catalog, c['text'].encode('utf-8'))[0] != c['valid']]
    if wrong:
        print(f'STALE verdicts: {wrong}')
        return 1
    print(f'OK: fixtures match the Python tooling ({len(contract["cases"])} archive, '
          f'{len(catalogs)} catalog cases)')
    return 0


def main():
    if '--check' in sys.argv[1:]:
        return check()
    for name, value in generate().items():
        (HERE / name).write_bytes((json.dumps(value, indent=1) + '\n').encode('ascii'))
        print(f'wrote {name}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
