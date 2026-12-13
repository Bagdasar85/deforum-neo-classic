#!/usr/bin/env python3
"""Verify an engine release archive against its manifest.

Needs no Git checkout and never extracts anything to disk. Checks integrity only:
it cannot tell who produced the two files.
"""
import argparse
import io
import json
import re
import stat
import struct
import sys
import zipfile
import zlib
from pathlib import Path

import release_common as rc
from release_common import ReleaseError

_EOCD = struct.Struct('<4s4H2LH')
_LOCAL = struct.Struct('<4s5H3L2H')


def _require(condition, message):
    if not condition:
        raise ReleaseError(message)


def _keys(value, expected, where):
    _require(isinstance(value, dict), f'{where} must be an object')
    missing = sorted(set(expected) - value.keys())
    unknown = sorted(value.keys() - set(expected))
    _require(not missing, f'{where} is missing field(s): {", ".join(missing)}')
    _require(not unknown, f'{where} has unknown field(s): {", ".join(unknown)[:200]}')


def _is_size(value):
    return type(value) is int and value >= 0


def _is_hex(value, *lengths):
    return isinstance(value, str) and len(value) in lengths and re.fullmatch(r'[0-9a-f]+', value) is not None


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), 'manifest contains a duplicate JSON key')
    return result


def _reject_constant(name):
    raise ReleaseError(f'manifest contains the non-JSON value {name}')


def parse_manifest(data):
    """Parse manifest bytes and check the schema. Returns the manifest dictionary."""
    _require(len(data) <= rc.MAX_MANIFEST_SIZE, 'manifest exceeds the size limit')
    try:
        manifest = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_object,
                              parse_constant=_reject_constant)
    except (ValueError, RecursionError) as e:
        raise ReleaseError(f'manifest is not valid UTF-8 JSON: {e}') from None

    _require(isinstance(manifest, dict), 'manifest must be a JSON object')
    schema = manifest.get('schema_version')
    _require(type(schema) is int and schema == rc.SCHEMA_VERSION, f'unsupported schema_version: {schema!r}')
    _keys(manifest, ('schema_version', 'product', 'version', 'channel', 'source_commit', 'release_tag',
                     'minimum_manager_version', 'installation', 'archive', 'compatibility', 'files'), 'manifest')
    _require(manifest['product'] == rc.PRODUCT, f'wrong product: {manifest["product"]!r}')
    version = manifest['version']
    _require(rc.is_version(version), f'invalid version: {version!r}')
    _require(manifest['channel'] in rc.CHANNELS, f'invalid channel: {manifest["channel"]!r}')
    _require(_is_hex(manifest['source_commit'], 40, 64), 'source_commit must be a full lowercase commit SHA')
    _require(manifest['release_tag'] == rc.TAG_PREFIX + version,
             f'release_tag {manifest["release_tag"]!r} does not match version {version}')
    _require(rc.is_version(manifest['minimum_manager_version']), 'invalid minimum_manager_version')

    _keys(manifest['installation'], ('directory_name',), 'installation')
    _require(manifest['installation']['directory_name'] == rc.INSTALL_DIRECTORY,
             f'installation.directory_name must be {rc.INSTALL_DIRECTORY!r}')

    archive = manifest['archive']
    _keys(archive, ('filename', 'sha256', 'size_bytes'), 'archive')
    _require(archive['filename'] == rc.archive_name(version),
             f'archive.filename must be {rc.archive_name(version)!r}')
    _require(_is_hex(archive['sha256'], 64), 'archive.sha256 must be 64 lowercase hex characters')
    _require(_is_size(archive['size_bytes']) and archive['size_bytes'] > 0, 'invalid archive.size_bytes')
    _require(archive['size_bytes'] <= rc.MAX_ARCHIVE_SIZE, 'archive.size_bytes exceeds the archive size limit')

    compatibility = manifest['compatibility']
    _keys(compatibility, ('target', 'tested_configurations'), 'compatibility')
    _require(compatibility['target'] == rc.COMPATIBILITY_TARGET, 'unexpected compatibility.target')
    tested = compatibility['tested_configurations']
    _require(isinstance(tested, list) and all(isinstance(t, dict) for t in tested),
             'compatibility.tested_configurations must be a list of objects')

    files = manifest['files']
    _require(isinstance(files, list) and files, 'files must be a non-empty list')
    _require(len(files) <= rc.MAX_ENTRIES, f'files exceeds the limit of {rc.MAX_ENTRIES} entries')
    total = 0
    for entry in files:
        _keys(entry, ('path', 'size_bytes', 'sha256'), 'files entry')
        _require(isinstance(entry['path'], str), 'files path must be a string')
        _require(_is_size(entry['size_bytes']), f'invalid size_bytes for {entry["path"][:200]!r}')
        _require(entry['size_bytes'] <= rc.MAX_FILE_SIZE, f'{entry["path"][:200]!r} exceeds the file size limit')
        _require(_is_hex(entry['sha256'], 64), f'invalid sha256 for {entry["path"][:200]!r}')
        total += entry['size_bytes']
    _require(total <= rc.MAX_TOTAL_SIZE, 'expanded size exceeds the limit')

    paths = [entry['path'] for entry in files]
    rc.check_path_set(paths)
    _require(paths == sorted(paths), 'files must be sorted by path')
    for path in paths:
        violation = rc.policy_violation(path)
        _require(violation is None, f'{path!r} is not allowed in the package: {violation}')
    absent = sorted(set(rc.REQUIRED_FILES) - set(paths))
    _require(not absent, f'required file(s) not in the package: {", ".join(absent)}')
    return manifest


def _central_directory(data):
    """Entries of a ZIP that has nothing before, between or after its records."""
    _require(len(data) >= _EOCD.size, 'archive is too short to be a ZIP')
    end = len(data) - _EOCD.size
    signature, disk, cd_disk, disk_entries, entries, cd_size, cd_offset, comment = _EOCD.unpack_from(data, end)
    _require(signature == b'PK\x05\x06' and comment == 0,
             'archive does not end with a plain ZIP end record (truncated, comment or trailing data)')
    _require(disk == 0 and cd_disk == 0 and disk_entries == entries, 'multi-disk archives are not supported')
    _require(entries <= rc.MAX_ENTRIES, f'archive exceeds the limit of {rc.MAX_ENTRIES} entries')
    _require(cd_offset + cd_size == end, 'archive has data outside the ZIP structure')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
    except Exception as e:
        raise ReleaseError(f'unreadable ZIP directory: {e}') from None
    _require(len(infos) == entries, 'ZIP entry count does not match the end record')
    return infos, cd_offset


def _check_entry_type(info):
    name = info.orig_filename
    _require(not name.endswith('/'), f'directory entry is not allowed: {name!r}')
    mode_type = stat.S_IFMT(info.external_attr >> 16)
    _require(mode_type in (0, stat.S_IFREG), f'symbolic link or special entry: {name!r}')
    _require(not info.external_attr & 0x0418, f'directory, volume or reparse-point attribute: {name!r}')
    _require(info.flag_bits & ~0x0006 == 0, f'encrypted or streamed entry: {name!r}')
    _require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
             f'unsupported compression method: {name!r}')
    _require(not info.extra and not info.comment, f'extra fields or entry comment: {name!r}')


def _read_entry(data, info, offset):
    """Content of the entry whose local header starts at `offset`, and where the record ends."""
    name = info.orig_filename
    _require(info.header_offset == offset, f'gap, overlap or reordering before {name!r}')
    _require(offset + _LOCAL.size <= len(data), f'truncated local header: {name!r}')
    header = _LOCAL.unpack_from(data, offset)
    signature, _, flags, method, _, _, crc, packed, size, name_length, extra_length = header
    start = offset + _LOCAL.size + name_length
    _require(signature == b'PK\x03\x04' and extra_length == 0
             and data[offset + _LOCAL.size:start] == name.encode('ascii')
             and (flags, method, crc, packed, size)
             == (info.flag_bits, info.compress_type, info.CRC, info.compress_size, info.file_size),
             f'local header disagrees with the ZIP directory: {name!r}')
    raw = data[start:start + packed]
    _require(len(raw) == packed, f'truncated data: {name!r}')
    if method == zipfile.ZIP_DEFLATED:
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        try:
            content = inflater.decompress(raw, size + 1)  # never more than one byte past the declared size
        except zlib.error as e:
            raise ReleaseError(f'corrupt compressed data in {name!r}: {e}') from None
        _require(inflater.eof and not inflater.unused_data, f'compressed data does not match its size: {name!r}')
    else:
        content = raw
    _require(len(content) == size, f'expanded size mismatch: {name!r}')
    _require(zlib.crc32(content) == info.CRC, f'CRC mismatch: {name!r}')
    return content, start + packed


def verify_bytes(archive_data, manifest_data, archive_filename):
    """Verify in-memory artifacts. Returns the manifest, raises ReleaseError on any problem."""
    manifest = parse_manifest(manifest_data)
    expected = manifest['archive']
    _require(archive_filename == expected['filename'],
             f'archive file is named {archive_filename!r}, manifest expects {expected["filename"]!r}')
    _require(len(archive_data) == expected['size_bytes'],
             f'archive size is {len(archive_data)}, manifest expects {expected["size_bytes"]}')
    _require(rc.sha256(archive_data) == expected['sha256'], 'archive SHA-256 does not match the manifest')

    infos, cd_offset = _central_directory(archive_data)
    names = [info.orig_filename for info in infos]
    rc.check_path_set(names)
    listed = {entry['path']: entry for entry in manifest['files']}
    unexpected = sorted(set(names) - listed.keys())
    missing = sorted(listed.keys() - set(names))
    _require(not unexpected, f'{len(unexpected)} file(s) not in the manifest, e.g. {unexpected[:3]}')
    _require(not missing, f'{len(missing)} manifest file(s) not in the archive, e.g. {missing[:3]}')

    offset = 0
    for info in sorted(infos, key=lambda i: i.header_offset):
        _check_entry_type(info)
        entry = listed[info.orig_filename]
        # Declared size first, so nothing larger than the manifest allows is ever expanded.
        _require(info.file_size == entry['size_bytes'], f'size mismatch: {info.orig_filename!r}')
        content, offset = _read_entry(archive_data, info, offset)
        _require(rc.sha256(content) == entry['sha256'], f'SHA-256 mismatch: {info.orig_filename!r}')
        if info.orig_filename == 'VERSION':
            _require(rc.read_version(content) == manifest['version'],
                     'VERSION inside the archive does not match the manifest version')
    _require(offset == cd_offset, 'archive has unlisted data before the ZIP directory')
    return manifest


def _read_limited(path, limit):
    try:
        with open(path, 'rb') as handle:
            data = handle.read(limit + 1)
    except OSError as e:
        raise ReleaseError(f'cannot read {path}: {e}') from None
    _require(len(data) <= limit, f'{path.name} exceeds the size limit of {limit} bytes')
    return data


def verify_files(archive_path, manifest_path):
    archive_path, manifest_path = Path(archive_path), Path(manifest_path)
    return verify_bytes(_read_limited(archive_path, rc.MAX_ARCHIVE_SIZE),
                        _read_limited(manifest_path, rc.MAX_MANIFEST_SIZE), archive_path.name)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Verify a Deforum Neo Classic engine release package.')
    parser.add_argument('archive', help='path to the release ZIP')
    parser.add_argument('manifest', help='path to its manifest JSON')
    args = parser.parse_args(argv)
    try:
        manifest = verify_files(args.archive, args.manifest)
    except ReleaseError as e:
        print(f'VERIFICATION FAILED: {e}', file=sys.stderr)
        return 1
    print(f'OK: {manifest["archive"]["filename"]}')
    print(f'  version        {manifest["version"]} (channel: {manifest["channel"]})')
    print(f'  source commit  {manifest["source_commit"]}')
    print(f'  files          {len(manifest["files"])}')
    print(f'  expanded bytes {sum(f["size_bytes"] for f in manifest["files"])}')
    print(f'  archive bytes  {manifest["archive"]["size_bytes"]}')
    print(f'  archive sha256 {manifest["archive"]["sha256"]}')
    print('Integrity only: this does not authenticate the publisher or approve a release.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
