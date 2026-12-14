using System.Buffers.Binary;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;

namespace NeoClassicManager.Core;

/// <summary>
/// Verifies an engine archive against its manifest, mirroring verify_bytes in tools/release/verify_release.py;
/// that file is the authority and Fixtures/archive-contract.json checks that both give the same verdict.
///
/// The container is read by this class rather than by ZipArchive, which hides local headers, gaps, attributes
/// and extra fields. Only the plain ZIP the release builder writes is accepted. Decompression is the .NET
/// DeflateStream. Integrity only: it says nothing about who produced the two files.
/// </summary>
public static class EngineArchiveVerifier
{
    private const int EndSize = 22, CentralSize = 46, LocalSize = 30;
    private const uint EndSignature = 0x06054b50, CentralSignature = 0x02014b50, LocalSignature = 0x04034b50;
    private const int Stored = 0, Deflated = 8;
    private const int MaxExtractVersion = 63; // newer ones are refused by Python's zipfile as well

    private sealed record Entry(
        string Name, int ExtractVersion, int Flags, int Method, uint Crc, long PackedSize, long Size,
        int ExtraLength, int CommentLength, int Disk, uint Attributes, long HeaderOffset);

    /// <summary>Verifies two local files. Any channel: eligibility for installation is decided elsewhere.</summary>
    public static Result<ReleaseManifest> VerifyFiles(
        string archivePath, string manifestPath, IProgress<OperationProgress>? progress = null,
        CancellationToken token = default)
    {
        try
        {
            var manifestData = ReadLimited(manifestPath, ReleaseManifest.MaxManifestSize);
            var manifest = ParseManifest(manifestData);
            var archive = ReadLimited(archivePath, ReleaseManifest.MaxArchiveSize);
            Verify(archive, manifest, Path.GetFileName(archivePath), null, progress, token);
            progress?.Report(new(OperationStage.Completed));
            return Result<ReleaseManifest>.Ok(manifest);
        }
        catch (OperationFailedException e)
        {
            return Result<ReleaseManifest>.Failed(e.Failure);
        }
        catch (OperationCanceledException)
        {
            return Result<ReleaseManifest>.Failed(new(FailureKind.Cancelled, "cancelled"));
        }
    }

    internal static ReleaseManifest ParseManifest(byte[] data) =>
        ReleaseManifest.TryParse(data, out var manifest, out var error)
            ? manifest!
            : throw new OperationFailedException(FailureKind.InvalidManifest, error!);

    internal static byte[] ReadLimited(string path, long limit)
    {
        try
        {
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            var buffer = new byte[(int)Math.Min(stream.Length, limit) + 1];
            int read = stream.ReadAtLeast(buffer, buffer.Length, throwOnEndOfStream: false);
            if (read > limit || stream.Length > limit)
                throw new OperationFailedException(FailureKind.InvalidArchive,
                    $"{Path.GetFileName(path)} exceeds the size limit of {limit} bytes");
            return buffer[..read];
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException
            or NotSupportedException)
        {
            throw new OperationFailedException(FailureKind.FileSystem, $"cannot read {path}: {e.Message}");
        }
    }

    /// <summary>
    /// Every container check runs first; <paramref name="extract"/> then receives each file only after its own
    /// content has been verified. A later failure still rejects the whole package.
    /// </summary>
    internal static void Verify(
        byte[] archive, ReleaseManifest manifest, string archiveFileName, Action<ManifestFile, byte[]>? extract,
        IProgress<OperationProgress>? progress, CancellationToken token)
    {
        progress?.Report(new(OperationStage.VerifyingArchive));
        token.ThrowIfCancellationRequested();
        Require(archiveFileName == manifest.ArchiveFileName,
            $"archive file is named '{archiveFileName}', the manifest expects '{manifest.ArchiveFileName}'");
        Matches(archive.Length == manifest.ArchiveSizeBytes,
            $"archive size is {archive.Length}, the manifest expects {manifest.ArchiveSizeBytes}");
        Matches(Convert.ToHexStringLower(SHA256.HashData(archive)) == manifest.ArchiveSha256,
            "archive SHA-256 does not match the manifest");

        var (entries, directoryOffset) = CentralDirectory(archive);
        var pathProblem = ReleaseManifest.PathSetProblem(entries.Select(e => e.Name));
        Require(pathProblem is null, pathProblem ?? "");
        var listed = manifest.Files.ToDictionary(f => f.Path, StringComparer.Ordinal);
        var unexpected = entries.Count(e => !listed.ContainsKey(e.Name));
        Require(unexpected == 0, $"{unexpected} file(s) in the archive are not in the manifest");
        // Names are unique, so equal counts now mean that nothing is missing.
        Require(entries.Count == listed.Count, $"{listed.Count - entries.Count} manifest file(s) are not in the archive");

        entries.Sort((a, b) => a.HeaderOffset.CompareTo(b.HeaderOffset));
        var data = new List<(Entry Entry, int Start)>(entries.Count);
        long offset = 0;
        foreach (var entry in entries)
        {
            CheckType(entry);
            Matches(entry.Size == listed[entry.Name].SizeBytes, $"size mismatch: '{entry.Name}'");
            int start = LocalHeader(archive, entry, offset);
            data.Add((entry, start));
            offset = start + entry.PackedSize;
        }
        Require(offset == directoryOffset, "archive has unlisted data before the ZIP directory");

        var stage = extract is null ? OperationStage.VerifyingArchive : OperationStage.PreparingFiles;
        for (int i = 0; i < data.Count; i++)
        {
            token.ThrowIfCancellationRequested();
            var (entry, start) = data[i];
            var file = listed[entry.Name];
            var content = Content(archive, entry, start, token);
            Matches(Crc32(content) == entry.Crc, $"CRC mismatch: '{entry.Name}'");
            Matches(Convert.ToHexStringLower(SHA256.HashData(content)) == file.Sha256,
                $"SHA-256 mismatch: '{entry.Name}'");
            if (entry.Name == "VERSION")
                Matches(VersionText(content) == manifest.Version,
                    "VERSION inside the archive does not match the manifest version");
            extract?.Invoke(file, content);
            progress?.Report(new(stage, FilesDone: i + 1, FilesTotal: data.Count));
        }
        token.ThrowIfCancellationRequested();
    }

    /// <summary>Entries of a ZIP with one end record and a directory that fills the space before it exactly.</summary>
    private static (List<Entry> Entries, long Offset) CentralDirectory(byte[] data)
    {
        Require(data.Length >= EndSize, "archive is too short to be a ZIP");
        int end = data.Length - EndSize;
        var record = data.AsSpan(end);
        Require(U32(record, 0) == EndSignature && U16(record, 20) == 0,
            "archive does not end with a plain ZIP end record (truncated, comment or trailing data)");
        int count = U16(record, 10);
        Require(U16(record, 4) == 0 && U16(record, 6) == 0 && U16(record, 8) == count,
            "multi-disk archives are not supported");
        Require(count <= ReleaseManifest.MaxEntries, "archive exceeds the entry limit");
        long size = U32(record, 12), offset = U32(record, 16);
        // Also excludes ZIP64, whose extra records would sit between the directory and the end record.
        Require(offset + size == end, "archive has data outside the ZIP structure");

        var entries = new List<Entry>(count);
        int at = (int)offset;
        for (int i = 0; i < count; i++)
        {
            Require(end - at >= CentralSize, "truncated ZIP directory");
            var header = data.AsSpan(at, CentralSize);
            Require(U32(header, 0) == CentralSignature, "damaged ZIP directory");
            int nameLength = U16(header, 28), extra = U16(header, 30), comment = U16(header, 32);
            Require(end - at - CentralSize >= nameLength + extra + comment, "truncated ZIP directory");
            var name = data.AsSpan(at + CentralSize, nameLength);
            // Outside printable ASCII the path policy rejects the name whatever its encoding.
            Require(!name.ContainsAnyExceptInRange((byte)0x20, (byte)0x7E),
                "unsafe path: only printable ASCII is supported");
            entries.Add(new(Encoding.ASCII.GetString(name), header[6], U16(header, 8), U16(header, 10),
                U32(header, 16), U32(header, 20), U32(header, 24), extra, comment, U16(header, 34),
                U32(header, 38), U32(header, 42)));
            at += CentralSize + nameLength + extra + comment;
        }
        Require(at == end, "ZIP entry count does not match the directory");
        return (entries, offset);
    }

    private static void CheckType(Entry entry)
    {
        var name = entry.Name;
        uint type = (entry.Attributes >> 16) & 0xF000; // Unix file type, when the writer recorded one
        Require(type is 0 or 0x8000, $"symbolic link or special entry: '{name}'");
        // Directory (0x10), volume label (0x08) and reparse point (0x400) DOS attributes.
        Require((entry.Attributes & 0x0418) == 0, $"directory, volume or reparse-point attribute: '{name}'");
        // Only the two deflate option bits: no encryption, data descriptor or other feature.
        Require((entry.Flags & ~0x0006) == 0, $"encrypted or streamed entry: '{name}'");
        Require(entry.Method is Stored or Deflated, $"unsupported compression method: '{name}'");
        Require(entry.ExtraLength == 0 && entry.CommentLength == 0, $"extra fields or entry comment: '{name}'");
        Require(entry.ExtractVersion <= MaxExtractVersion && entry.Disk == 0,
            $"unsupported ZIP feature: '{name}'");
    }

    /// <summary>Checks the local header at <paramref name="offset"/> and returns where the data starts.</summary>
    private static int LocalHeader(byte[] data, Entry entry, long offset)
    {
        var name = entry.Name;
        Require(entry.HeaderOffset == offset, $"gap, overlap or reordering before '{name}'");
        Require(offset + LocalSize <= data.Length, $"truncated local header: '{name}'");
        var header = data.AsSpan((int)offset, LocalSize);
        int start = (int)offset + LocalSize + name.Length;
        Require(U32(header, 0) == LocalSignature && U16(header, 26) == name.Length && U16(header, 28) == 0
            && start <= data.Length
            && data.AsSpan((int)offset + LocalSize, name.Length).SequenceEqual(Encoding.ASCII.GetBytes(name))
            && U16(header, 6) == entry.Flags && U16(header, 8) == entry.Method && U32(header, 14) == entry.Crc
            && U32(header, 18) == entry.PackedSize && U32(header, 22) == entry.Size,
            $"local header disagrees with the ZIP directory: '{name}'");
        Require(entry.PackedSize <= data.Length - start, $"truncated data: '{name}'");
        return start;
    }

    private static byte[] Content(byte[] archive, Entry entry, int start, CancellationToken token)
    {
        int packed = (int)entry.PackedSize, size = (int)entry.Size; // both bounded by the checks above
        if (entry.Method == Stored)
        {
            Matches(packed == size, $"expanded size mismatch: '{entry.Name}'");
            return archive.AsSpan(start, packed).ToArray();
        }

        // DeflateStream alone reports neither a truncated stream nor bytes after its end. Fed one byte at a
        // time, it takes exactly the bytes of the stream: asking for more than there are means it never ended,
        // and leaving some unread means something follows it. That is Python's "eof and not unused_data".
        var source = new OneByteStream(archive, start, packed, token);
        var buffer = new byte[size + 1]; // never more than one byte past the declared size
        int length;
        try
        {
            using var inflater = new DeflateStream(source, CompressionMode.Decompress);
            length = inflater.ReadAtLeast(buffer, buffer.Length, throwOnEndOfStream: false);
        }
        catch (InvalidDataException)
        {
            throw new OperationFailedException(FailureKind.InvalidArchive,
                $"corrupt compressed data in '{entry.Name}'");
        }
        Matches(length == size, $"expanded size mismatch: '{entry.Name}'");
        Require(!source.ReadPastEnd && source.Remaining == 0,
            $"compressed data does not match its size: '{entry.Name}'");
        return buffer[..size];
    }

    /// <summary>VERSION as release_common.read_version reads it (Python also strips U+001C to U+001F).</summary>
    private static string? VersionText(byte[] content)
    {
        try
        {
            var text = new UTF8Encoding(false, throwOnInvalidBytes: true).GetString(content);
            if (text.StartsWith('﻿')) text = text[1..];
            int from = 0, to = text.Length;
            static bool Space(char c) => char.IsWhiteSpace(c) || c is >= '\u001c' and <= '\u001f';
            while (from < to && Space(text[from])) from++;
            while (to > from && Space(text[to - 1])) to--;
            return text[from..to];
        }
        catch (DecoderFallbackException)
        {
            return null;
        }
    }

    private static readonly uint[] CrcTable = Enumerable.Range(0, 256).Select(n =>
    {
        uint c = (uint)n;
        for (int k = 0; k < 8; k++) c = (c & 1) != 0 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
        return c;
    }).ToArray();

    private static uint Crc32(ReadOnlySpan<byte> data)
    {
        uint c = 0xFFFFFFFF;
        foreach (var b in data) c = CrcTable[(byte)(c ^ b)] ^ (c >> 8);
        return ~c;
    }

    private static int U16(ReadOnlySpan<byte> data, int at) => BinaryPrimitives.ReadUInt16LittleEndian(data[at..]);
    private static uint U32(ReadOnlySpan<byte> data, int at) => BinaryPrimitives.ReadUInt32LittleEndian(data[at..]);

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new OperationFailedException(FailureKind.InvalidArchive, message);
    }

    private static void Matches(bool condition, string message)
    {
        if (!condition) throw new OperationFailedException(FailureKind.IntegrityMismatch, message);
    }

    /// <summary>Hands out one byte per read and records a request beyond the last one.</summary>
    private sealed class OneByteStream(byte[] data, int start, int length, CancellationToken token) : Stream
    {
        private int _used;
        private int _sinceCheck;

        public bool ReadPastEnd { get; private set; }
        public int Remaining => length - _used;

        public override int Read(Span<byte> buffer)
        {
            if (buffer.IsEmpty) return 0;
            if (_used == length)
            {
                ReadPastEnd = true;
                return 0;
            }
            if (++_sinceCheck == 4096)
            {
                _sinceCheck = 0;
                token.ThrowIfCancellationRequested();
            }
            buffer[0] = data[start + _used++];
            return 1;
        }

        public override int Read(byte[] buffer, int offset, int count) => Read(buffer.AsSpan(offset, count));
        public override bool CanRead => true;
        public override bool CanSeek => false;
        public override bool CanWrite => false;
        public override long Length => throw new NotSupportedException();
        public override long Position
        {
            get => throw new NotSupportedException();
            set => throw new NotSupportedException();
        }
        public override void Flush() { }
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
    }
}
