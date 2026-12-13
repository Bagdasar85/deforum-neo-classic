namespace NeoClassicManager.Core;

internal enum EntryKind { Missing, File, Directory, ReparsePoint, AccessDenied, Invalid, Unreadable }

internal enum ReadStatus { Ok, Missing, TooLarge, Redirected, Unreadable }

/// <summary>
/// Read-only access that never follows a reparse point (junction, symbolic link, mount point, cloud placeholder).
/// Every answer is a snapshot: code that later modifies files has to check again.
/// </summary>
internal static class SafeFileSystem
{
    public static bool IsUncertain(EntryKind kind) =>
        kind is EntryKind.ReparsePoint or EntryKind.AccessDenied or EntryKind.Invalid or EntryKind.Unreadable;

    /// <summary>What is at <paramref name="path"/> itself. The ancestors are the caller's responsibility.</summary>
    public static EntryKind Probe(string path)
    {
        try
        {
            var attributes = File.GetAttributes(path);
            if ((attributes & FileAttributes.ReparsePoint) != 0) return EntryKind.ReparsePoint;
            return (attributes & FileAttributes.Directory) != 0 ? EntryKind.Directory : EntryKind.File;
        }
        catch (FileNotFoundException) { return EntryKind.Missing; }
        catch (DirectoryNotFoundException) { return EntryKind.Missing; }
        catch (UnauthorizedAccessException) { return EntryKind.AccessDenied; }
        catch (Exception e) when (e is PathTooLongException or ArgumentException or NotSupportedException)
        {
            return EntryKind.Invalid;
        }
        catch (IOException) { return EntryKind.Unreadable; }
    }

    /// <summary>
    /// Probes a '/'-separated path below <paramref name="root"/>, one component at a time. A redirected or
    /// unreadable component ends the walk and is returned in <paramref name="offending"/>.
    /// </summary>
    public static EntryKind ProbeBelow(string root, string relative, out string offending)
    {
        var current = root;
        var kind = EntryKind.Directory;
        foreach (var segment in relative.Split('/'))
        {
            if (kind != EntryKind.Directory)
            {
                offending = current;
                return IsUncertain(kind) ? kind : EntryKind.Missing;
            }
            current = Path.Combine(current, segment);
            kind = Probe(current);
        }
        offending = current;
        return kind;
    }

    /// <summary>Probes a full path including every ancestor below the drive or share root.</summary>
    public static EntryKind ProbeFromRoot(string fullPath, out string offending)
    {
        var root = Path.GetPathRoot(fullPath) ?? "";
        var rest = fullPath[root.Length..].Replace('\\', '/').Trim('/');
        if (rest.Length == 0)
        {
            offending = fullPath;
            return Probe(fullPath);
        }
        return ProbeBelow(root, rest, out offending);
    }

    /// <summary>Reads a regular file of at most <paramref name="limit"/> bytes below <paramref name="root"/>.</summary>
    public static ReadStatus ReadBounded(string root, string relative, int limit, out byte[] data)
    {
        data = [];
        var kind = ProbeBelow(root, relative, out var path);
        if (kind == EntryKind.Missing) return ReadStatus.Missing;
        if (kind == EntryKind.ReparsePoint) return ReadStatus.Redirected;
        if (kind != EntryKind.File) return ReadStatus.Unreadable;
        try
        {
            using var stream = OpenShared(path);
            var buffer = new byte[(int)Math.Min(stream.Length, limit) + 1];
            int read = stream.ReadAtLeast(buffer, buffer.Length, throwOnEndOfStream: false);
            if (read > limit || stream.Length > limit) return ReadStatus.TooLarge;
            data = buffer[..read];
            return ReadStatus.Ok;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return ReadStatus.Unreadable;
        }
    }

    public static FileStream OpenShared(string path) => new(
        path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete,
        bufferSize: 81920, FileOptions.SequentialScan);

    /// <summary>
    /// Immediate children only; reparse points are listed, never entered. Returns false when the directory could
    /// not be read completely or holds more than <paramref name="limit"/> entries.
    /// </summary>
    public static bool TryList(string directory, int limit, CancellationToken token, List<FileSystemInfo> entries)
    {
        try
        {
            foreach (var entry in new DirectoryInfo(directory).EnumerateFileSystemInfos())
            {
                token.ThrowIfCancellationRequested();
                if (entries.Count >= limit) return false;
                entries.Add(entry);
            }
            return true;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    /// <summary>Win32 silently drops a trailing dot or space, so such a name would open another object.</summary>
    public static bool IsAmbiguousName(string name) => name.EndsWith('.') || name.EndsWith(' ');

    public static bool SamePath(string left, string right) =>
        string.Equals(left, right, StringComparison.OrdinalIgnoreCase);
}
