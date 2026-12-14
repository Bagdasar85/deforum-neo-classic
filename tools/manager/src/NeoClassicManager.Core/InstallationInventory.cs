using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

namespace NeoClassicManager.Core;

/// <summary>Bounds of the inventory. There is no byte limit: a user's installation may hold large models.</summary>
public sealed record InventoryLimits
{
    public int MaxEntries { get; init; } = 200_000;
    public int MaxDepth { get; init; } = 64;
}

internal enum InventoryProblem { None, Redirected, AmbiguousName, Unreadable, Changed, NameCollision }

/// <param name="IsOrdinaryCache">A compiled file CPython writes itself and can write again.</param>
internal sealed record InventoryEntry(
    string Path,
    ItemKind Kind,
    long Size,
    string? Sha256,
    FileAttributes Attributes,
    InventoryProblem Problem = InventoryProblem.None,
    bool IsOrdinaryCache = false);

/// <param name="Complete">False when anything could not be listed or a limit was reached.</param>
internal sealed record Inventory(IReadOnlyList<InventoryEntry> Entries, bool Complete, bool LimitReached);

/// <summary>
/// Every object below one directory, including hidden files, empty directories and Git data. Reparse points are
/// recorded and never entered. Nothing is left out quietly: what cannot be read is a problem on its entry.
/// </summary>
internal static class InstallationInventory
{
    private static readonly Regex CacheName = new(
        @"^.+\.(cpython|pypy)-?\d+(\.opt-[0-9])?\.py[co]$",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    public static Inventory Take(string root, InventoryLimits limits, CancellationToken token)
    {
        var entries = new List<InventoryEntry>();
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var pending = new Stack<(string Directory, string Relative, int Depth)>();
        pending.Push((root, "", 0));
        bool complete = true, limitReached = false;
        int remaining = limits.MaxEntries;

        while (pending.Count > 0)
        {
            var (directory, relative, depth) = pending.Pop();
            var children = new List<FileSystemInfo>();
            if (!SafeFileSystem.TryList(directory, remaining, token, children))
            {
                complete = false;
                if (children.Count >= remaining) limitReached = true;
                else if (relative.Length > 0) MarkUnreadable(entries, relative.TrimEnd('/'));
            }
            remaining -= children.Count;

            foreach (var child in children)
            {
                token.ThrowIfCancellationRequested();
                var path = relative + child.Name;
                var attributes = child.Attributes;
                bool isDirectory = (attributes & FileAttributes.Directory) != 0;
                var kind = isDirectory ? ItemKind.Directory : ItemKind.File;
                var problem = Problem(child.Name, path, attributes, names);

                if (problem != InventoryProblem.None)
                {
                    entries.Add(new(path, ItemKind.Other, 0, null, attributes, problem));
                }
                else if (isDirectory)
                {
                    entries.Add(new(path, kind, 0, null, attributes));
                    if (depth >= limits.MaxDepth) { complete = false; limitReached = true; }
                    else pending.Push((child.FullName, path + "/", depth + 1));
                }
                else
                {
                    entries.Add(Hash(child, path, attributes, token));
                }
            }
        }

        entries.Sort((a, b) => string.CompareOrdinal(a.Path, b.Path));
        complete &= entries.All(e => e.Problem == InventoryProblem.None);
        return new(entries, complete, limitReached);
    }

    /// <summary>One line per object, so that a later inventory can be compared with this one.</summary>
    public static string Digest(Inventory inventory)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach (var entry in inventory.Entries)
            hash.AppendData(Encoding.UTF8.GetBytes($"{entry.Path}\0{entry.Kind}\0{entry.Size}\0{entry.Sha256}\n"));
        return Convert.ToHexStringLower(hash.GetHashAndReset());
    }

    /// <summary>Why the object may not be read or carried over, before it is opened at all.</summary>
    /// <param name="seen">Relative paths already met; an NTFS folder can be made case-sensitive.</param>
    internal static InventoryProblem Problem(
        string name, string relative, FileAttributes attributes, HashSet<string> seen) =>
        (attributes & FileAttributes.ReparsePoint) != 0 ? InventoryProblem.Redirected
        : IsUnsafeName(name) ? InventoryProblem.AmbiguousName
        : !seen.Add(relative) ? InventoryProblem.NameCollision
        : InventoryProblem.None;

    /// <summary>A name Win32 would resolve to something else: a trailing dot or space, or a device.</summary>
    internal static bool IsUnsafeName(string name) =>
        SafeFileSystem.IsAmbiguousName(name) || ReleaseManifest.IsReservedName(name);

    private static void MarkUnreadable(List<InventoryEntry> entries, string path)
    {
        int at = entries.FindIndex(e => e.Path == path);
        if (at >= 0) entries[at] = entries[at] with { Problem = InventoryProblem.Unreadable };
    }

    private static InventoryEntry Hash(
        FileSystemInfo file, string relative, FileAttributes attributes, CancellationToken token)
    {
        try
        {
            using var stream = SafeFileSystem.OpenShared(file.FullName);
            long length = stream.Length;
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            var buffer = new byte[81920];
            var header = new byte[4];
            long total = 0;
            int read;
            while ((read = stream.Read(buffer)) > 0)
            {
                token.ThrowIfCancellationRequested();
                for (int i = (int)Math.Min(total, header.Length); i < header.Length && i - total < read; i++)
                    header[i] = buffer[i - total];
                total += read;
                if (total > length) break; // grew while being read
                hash.AppendData(buffer, 0, read);
            }
            if (total != length)
                return new(relative, ItemKind.File, length, null, attributes, InventoryProblem.Changed);
            return new(relative, ItemKind.File, length, Convert.ToHexStringLower(hash.GetHashAndReset()), attributes,
                IsOrdinaryCache: IsOrdinaryCache(relative, length, header));
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return new(relative, ItemKind.File, 0, null, attributes, InventoryProblem.Unreadable);
        }
    }

    /// <summary>
    /// Inside __pycache__, named as CPython names its caches, and starting like one (a magic number ending in
    /// CR LF). The folder or the extension alone says nothing about what somebody put there.
    /// </summary>
    private static bool IsOrdinaryCache(string path, long length, byte[] header)
    {
        var segments = path.Split('/');
        return segments.Length > 1
            && string.Equals(segments[^2], "__pycache__", StringComparison.OrdinalIgnoreCase)
            && CacheName.IsMatch(segments[^1])
            && length >= 16 && header[2] == '\r' && header[3] == '\n';
    }
}
