namespace NeoClassicManager.Core;

/// <summary>
/// A new directory that belongs to one operation. It remembers what it created and removes only that: an object
/// somebody else put there stays, and is reported as a cleanup failure. Nothing is written or deleted through a
/// reparse point.
/// </summary>
internal sealed class OperationDirectory
{
    private const string LockName = ".lock";

    private readonly List<string> _files = [];
    private readonly List<string> _directories = [];
    private FileStream? _lock;

    private OperationDirectory(string path) => Path = path;

    public string Path { get; }

    /// <summary>"NeoClassicManager" below the user's temporary folder.</summary>
    public static string DefaultRoot => System.IO.Path.Combine(System.IO.Path.GetTempPath(), "NeoClassicManager");

    public static OperationDirectory Create(string root)
    {
        var full = InstallationInspector.Normalize(root)
            ?? throw Unsafe($"not a usable directory path: {root}");
        for (var parent = new DirectoryInfo(full); parent is not null; parent = parent.Parent)
            if (File.Exists(System.IO.Path.Combine(parent.FullName, "webui.py"))
                && File.Exists(System.IO.Path.Combine(parent.FullName, "modules", "extensions.py")))
                throw Unsafe($"the working directory would be inside a WebUI installation: {parent.FullName}");
        try
        {
            RequireDirectoryOrMissing(full);
            Directory.CreateDirectory(full);
            RequireDirectory(full);
            var operation = new OperationDirectory(System.IO.Path.Combine(full, Guid.NewGuid().ToString("N")));
            if (SafeFileSystem.Probe(operation.Path) != EntryKind.Missing)
                throw Unsafe($"{operation.Path} already exists");
            Directory.CreateDirectory(operation.Path);
            RequireDirectory(operation.Path);
            // Held until release: marks the directory as in use.
            operation._lock = new FileStream(
                System.IO.Path.Combine(operation.Path, LockName), FileMode.CreateNew, FileAccess.Write,
                FileShare.None);
            operation._files.Add(LockName);
            return operation;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            throw Unsafe($"cannot create a working directory below {full}: {e.Message}");
        }
    }

    public string FullPath(string relative)
    {
        var full = System.IO.Path.GetFullPath(System.IO.Path.Combine(Path, relative));
        if (!full.StartsWith(Path + System.IO.Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
            throw Unsafe($"'{relative}' leaves the working directory");
        return full;
    }

    /// <summary>A new file at a '/'-separated path; an existing object is never opened or replaced.</summary>
    public FileStream CreateFile(string relative)
    {
        var target = FullPath(relative);
        try
        {
            RequireDirectory(Path);
            var segments = relative.Split('/');
            var current = Path;
            for (int i = 0; i < segments.Length - 1; i++)
            {
                current = System.IO.Path.Combine(current, segments[i]);
                var partial = string.Join('/', segments[..(i + 1)]);
                var kind = SafeFileSystem.Probe(current);
                if (kind == EntryKind.Missing)
                {
                    Directory.CreateDirectory(current);
                    _directories.Add(partial);
                }
                else if (kind != EntryKind.Directory || !_directories.Contains(partial))
                {
                    throw Unsafe($"'{partial}' exists and was not created by this operation");
                }
            }
            var stream = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            _files.Add(relative);
            return stream;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            throw Unsafe($"cannot create '{relative}': {e.Message}");
        }
    }

    public void Write(string relative, byte[] data, CancellationToken token)
    {
        try
        {
            using var stream = CreateFile(relative);
            for (int at = 0; at < data.Length; at += 65536)
            {
                token.ThrowIfCancellationRequested();
                stream.Write(data, at, Math.Min(65536, data.Length - at));
            }
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            throw Unsafe($"cannot write '{relative}': {e.Message}");
        }
    }

    /// <summary>Renames a file this operation created; the target must not exist.</summary>
    public void Rename(string from, string to)
    {
        try
        {
            File.Move(FullPath(from), FullPath(to), overwrite: false);
            _files.Remove(from);
            _files.Add(to);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            throw Unsafe($"cannot rename '{from}': {e.Message}");
        }
    }

    /// <summary>Releases the lock and leaves everything in place.</summary>
    public void Keep()
    {
        _lock?.Dispose();
        _lock = null;
    }

    /// <summary>Removes what the operation created. Null on success, otherwise what was left behind.</summary>
    public string? Delete()
    {
        Keep();
        if (SafeFileSystem.Probe(Path) == EntryKind.Missing) return null;
        if (SafeFileSystem.ProbeFromRoot(Path, out var offending) != EntryKind.Directory)
            return $"{offending} is redirected or unreadable; nothing below {Path} was deleted";

        var problems = new List<string>();
        foreach (var relative in _files)
            Remove(relative, EntryKind.File, File.Delete, problems);
        foreach (var relative in Enumerable.Reverse(_directories))
            Remove(relative, EntryKind.Directory, p => Directory.Delete(p, recursive: false), problems);
        try
        {
            Directory.Delete(Path, recursive: false);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            problems.Add(e.Message);
        }
        return problems.Count == 0 ? null
            : $"temporary files remain in {Path}: {string.Join("; ", problems.Take(3))}";
    }

    private void Remove(string relative, EntryKind expected, Action<string> delete, List<string> problems)
    {
        var kind = SafeFileSystem.ProbeBelow(Path, relative, out var path);
        if (kind == EntryKind.Missing) return; // consumed or already removed
        if (kind != expected)
        {
            problems.Add($"{path} is not what was created there");
            return;
        }
        try
        {
            delete(path);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            problems.Add(e.Message);
        }
    }

    private static void RequireDirectory(string path)
    {
        if (SafeFileSystem.ProbeFromRoot(path, out var offending) != EntryKind.Directory)
            throw Unsafe($"{offending} is redirected, unreadable or not a directory");
    }

    private static void RequireDirectoryOrMissing(string path)
    {
        var kind = SafeFileSystem.ProbeFromRoot(path, out var offending);
        if (kind is not (EntryKind.Directory or EntryKind.Missing))
            throw Unsafe($"{offending} is redirected, unreadable or not a directory");
    }

    private static OperationFailedException Unsafe(string detail) => new(FailureKind.FileSystem, detail);
}
