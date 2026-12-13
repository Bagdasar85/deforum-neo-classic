using System.Security.Cryptography;

namespace NeoClassicManager.Core;

/// <summary>State of the managed files compared with the local manifest. It is not publisher authentication.</summary>
public enum IntegrityState { Unverified, MatchesLocalManifest, Modified, Incomplete, InspectionFailed }

public enum FileState { Modified, Missing, Unreadable, UnsafePath }

public sealed record FileFinding(string Path, FileState State);

/// <param name="UnmanagedFiles">
/// Everything the manifest does not list, apart from installation metadata and Python caches. A ".git/" entry
/// stands for the whole directory, which is not enumerated.
/// </param>
public sealed record IntegrityReport(
    IntegrityState State,
    int ManagedFiles,
    int MatchingFiles,
    IReadOnlyList<FileFinding> Findings,
    IReadOnlyList<string> UnmanagedFiles,
    IReadOnlyList<string> MetadataFiles,
    int CacheFiles,
    bool InventoryComplete,
    bool Cancelled)
{
    internal static IntegrityReport NotChecked(IntegrityState state) =>
        new(state, 0, 0, [], [], [], 0, InventoryComplete: false, Cancelled: false);
}

internal static class IntegrityInspector
{
    internal static readonly string[] MetadataNames = [".deforum-deploy.json", ".deforum-release.json"];

    public static IntegrityReport Inspect(
        string root, ReleaseManifest manifest, InspectionLimits limits, CancellationToken token)
    {
        var findings = new List<FileFinding>();
        var unmanaged = new List<string>();
        var metadata = new List<string>();
        int matching = 0, caches = 0;
        bool complete = false, cancelled = false;
        try
        {
            foreach (var file in manifest.Files)
            {
                token.ThrowIfCancellationRequested();
                var state = Check(root, file, token);
                if (state is null) matching++;
                else findings.Add(new(file.Path, state.Value));
            }
            complete = Inventory(root, manifest, limits, token, findings, unmanaged, metadata, ref caches);
        }
        catch (OperationCanceledException)
        {
            cancelled = true;
        }

        var state_ =
            cancelled || !complete
                || findings.Any(f => f.State is FileState.Unreadable or FileState.UnsafePath)
                ? IntegrityState.InspectionFailed
            : findings.Any(f => f.State == FileState.Missing) ? IntegrityState.Incomplete
            : findings.Count > 0 ? IntegrityState.Modified
            : IntegrityState.MatchesLocalManifest;
        unmanaged.Sort(StringComparer.Ordinal);
        return new(state_, manifest.Files.Count, matching, findings, unmanaged, metadata, caches, complete,
            cancelled);
    }

    /// <summary>Null when the installed file matches its manifest entry.</summary>
    private static FileState? Check(string root, ManifestFile file, CancellationToken token)
    {
        var kind = SafeFileSystem.ProbeBelow(root, file.Path, out var path);
        switch (kind)
        {
            case EntryKind.Missing: return FileState.Missing;
            case EntryKind.ReparsePoint: return FileState.UnsafePath;
            case EntryKind.Directory: return FileState.Modified;
            case not EntryKind.File: return FileState.Unreadable;
        }
        try
        {
            using var stream = SafeFileSystem.OpenShared(path);
            if (stream.Length != file.SizeBytes) return FileState.Modified;
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            var buffer = new byte[81920];
            long total = 0;
            int read;
            while ((read = stream.Read(buffer)) > 0)
            {
                token.ThrowIfCancellationRequested();
                total += read;
                if (total > file.SizeBytes) return FileState.Modified; // grew while being read
                hash.AppendData(buffer, 0, read);
            }
            return total == file.SizeBytes && Convert.ToHexStringLower(hash.GetHashAndReset()) == file.Sha256
                ? null : FileState.Modified;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return FileState.Unreadable;
        }
    }

    /// <summary>Lists what the manifest does not cover. False when the tree could not be listed completely.</summary>
    private static bool Inventory(
        string root, ReleaseManifest manifest, InspectionLimits limits, CancellationToken token,
        List<FileFinding> findings, List<string> unmanaged, List<string> metadata, ref int caches)
    {
        var managed = manifest.Files.Select(f => f.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var pending = new Stack<(string Directory, string Relative, int Depth)>();
        pending.Push((root, "", 0));
        bool complete = true;
        int remaining = limits.MaxInventoryEntries;

        while (pending.Count > 0)
        {
            var (directory, relative, depth) = pending.Pop();
            var entries = new List<FileSystemInfo>();
            complete &= SafeFileSystem.TryList(directory, remaining, token, entries);
            remaining -= entries.Count;
            foreach (var entry in entries)
            {
                var path = relative + entry.Name;
                bool isDirectory = (entry.Attributes & FileAttributes.Directory) != 0;
                if ((entry.Attributes & FileAttributes.ReparsePoint) != 0
                    || SafeFileSystem.IsAmbiguousName(entry.Name))
                {
                    // Never entered. A managed file behind it was already reported as unsafe.
                    findings.Add(new(isDirectory ? path + "/" : path, FileState.UnsafePath));
                }
                else if (isDirectory)
                {
                    if (string.Equals(entry.Name, ".git", StringComparison.OrdinalIgnoreCase))
                        unmanaged.Add(path + "/");
                    else if (depth >= limits.MaxDepth)
                        complete = false;
                    else
                        pending.Push((entry.FullName, path + "/", depth + 1));
                }
                else if (!managed.Contains(path))
                {
                    if (MetadataNames.Contains(path, StringComparer.OrdinalIgnoreCase)) metadata.Add(path);
                    else if (IsPythonCache(path)) caches++;
                    else unmanaged.Add(path);
                }
            }
        }
        return complete;
    }

    /// <summary>Only compiled files inside __pycache__: a .pyc elsewhere can be imported on its own.</summary>
    private static bool IsPythonCache(string path)
    {
        var segments = path.Split('/');
        return segments.Length > 1
            && string.Equals(segments[^2], "__pycache__", StringComparison.OrdinalIgnoreCase)
            && (path.EndsWith(".pyc", StringComparison.OrdinalIgnoreCase)
                || path.EndsWith(".pyo", StringComparison.OrdinalIgnoreCase));
    }
}
