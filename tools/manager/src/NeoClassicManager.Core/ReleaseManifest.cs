using System.Text;
using System.Text.Json;

namespace NeoClassicManager.Core;

public sealed record ManifestFile(string Path, long SizeBytes, string Sha256);

/// <summary>
/// Engine release manifest, schema 1. This mirrors parse_manifest in tools/release/verify_release.py together
/// with the limits and path policy of release_common.py; those Python files are the authority and
/// tests/Fixtures/manifest-contract.json checks that both sides give the same verdict.
/// A manifest that parses says nothing about who produced it.
/// </summary>
public sealed record ReleaseManifest(
    string Version,
    string Channel,
    string SourceCommit,
    string ReleaseTag,
    string MinimumManagerVersion,
    string ArchiveFileName,
    string ArchiveSha256,
    long ArchiveSizeBytes,
    IReadOnlyList<ManifestFile> Files)
{
    public const int SchemaVersion = 1;
    public const string Product = "deforum-neo-classic";
    public const string InstallDirectory = "sd-forge-deforum";
    internal const string ArtifactPrefix = "Deforum-Neo-Classic";
    internal const string TagPrefix = "engine-v";
    internal const string CompatibilityTarget = "Forge Neo";

    internal const int MaxEntries = 2000;
    internal const long MaxFileSize = 32L * 1024 * 1024;
    internal const long MaxTotalSize = 64L * 1024 * 1024;
    internal const long MaxArchiveSize = 32L * 1024 * 1024;
    internal const int MaxManifestSize = 2 * 1024 * 1024;
    internal const int MaxPathLength = 200;

    private static readonly string[] Channels = ["test", "stable"];
    private static readonly string[] IncludedDirectories = ["scripts", "javascript", "assets", "docs"];

    private static readonly string[] IncludedFiles =
    [
        "install.py", "preload.py", "requirements.txt", "requirements-wan.txt", "style.css",
        "VERSION", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
    ];

    private static readonly string[] ExcludedRoots =
    [
        ".github", ".vscode", ".gitignore", ".gitattributes", "tests", "tools",
        "pytest.ini", "requirements-dev.txt", "CONTRIBUTING.md",
    ];

    private static readonly string[] ExcludedFiles = ["scripts/deforum_helpers/parseq_adapter_test.py"];
    private static readonly string[] ForbiddenSegments = [".git", ".github", ".vscode", "tests", "testdata"];

    internal static readonly string[] RequiredFiles =
    [
        .. IncludedFiles,
        "scripts/deforum.py",
        "scripts/default_settings.txt",
        "scripts/deforum_helpers/forge_memory_compat.py",
        "scripts/deforum_helpers/114763196.jpg",
        "scripts/deforum_helpers/src/clipseg/LICENSE",
        "scripts/deforum_helpers/src/clipseg/weights/rd64-uni.pth",
        "javascript/deforum.js",
        "javascript/deforum-hints.js",
        "assets/neo-classic-overview.png",
        "docs/README.md",
    ];

    private static readonly HashSet<string> ReservedNames = new(
        new[] { "CON", "PRN", "AUX", "NUL", "CLOCK$", "CONIN$", "CONOUT$" }
            .Concat(from prefix in new[] { "COM", "LPT" } from n in Enumerable.Range(0, 10) select prefix + n),
        StringComparer.Ordinal);

    private sealed class Invalid(string message) : Exception(message);

    public static bool TryParse(byte[] data, out ReleaseManifest? manifest, out string? error)
    {
        try
        {
            manifest = Parse(data);
            error = null;
            return true;
        }
        catch (Exception e) when (e is Invalid or JsonException or DecoderFallbackException
            or InvalidOperationException)
        {
            // InvalidOperationException: a string holding an unpaired surrogate escape.
            manifest = null;
            error = e.Message;
            return false;
        }
    }

    private static ReleaseManifest Parse(byte[] data)
    {
        Require(data.Length <= MaxManifestSize, "manifest exceeds the size limit");
        var text = new UTF8Encoding(false, throwOnInvalidBytes: true).GetString(data);
        Require(!text.StartsWith('\uFEFF'), "manifest starts with a byte order mark");

        using var document = JsonDocument.Parse(text,
            new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 256 });
        var root = document.RootElement;
        Require(root.ValueKind == JsonValueKind.Object, "manifest must be a JSON object");

        Require(root.TryGetProperty("schema_version", out var schema) && TryInteger(schema, out var number)
            && number == SchemaVersion, "unsupported schema_version");
        CheckKeys(root, "manifest", "schema_version", "product", "version", "channel", "source_commit",
            "release_tag", "minimum_manager_version", "installation", "archive", "compatibility", "files");

        Require(Text(root, "product") == Product, "wrong product");
        var version = Text(root, "version");
        Require(IsVersion(version), "invalid version");
        var channel = Text(root, "channel");
        Require(Channels.Contains(channel), "invalid channel");
        var commit = Text(root, "source_commit");
        Require(IsHex(commit, 40) || IsHex(commit, 64), "source_commit must be a full lowercase commit SHA");
        var tag = Text(root, "release_tag");
        Require(tag == TagPrefix + version, "release_tag does not match the version");
        var minimumManager = Text(root, "minimum_manager_version");
        Require(IsVersion(minimumManager), "invalid minimum_manager_version");

        var installation = root.GetProperty("installation");
        CheckKeys(installation, "installation", "directory_name");
        Require(Text(installation, "directory_name") == InstallDirectory, "unexpected installation.directory_name");

        var archive = root.GetProperty("archive");
        CheckKeys(archive, "archive", "filename", "sha256", "size_bytes");
        var fileName = Text(archive, "filename");
        Require(fileName == $"{ArtifactPrefix}-{version}.zip", "unexpected archive.filename");
        var archiveHash = Text(archive, "sha256");
        Require(IsHex(archiveHash, 64), "invalid archive.sha256");
        var archiveSize = Size(archive, "size_bytes", MaxArchiveSize);
        Require(archiveSize > 0, "invalid archive.size_bytes");

        var compatibility = root.GetProperty("compatibility");
        CheckKeys(compatibility, "compatibility", "target", "tested_configurations");
        Require(Text(compatibility, "target") == CompatibilityTarget, "unexpected compatibility.target");
        var tested = compatibility.GetProperty("tested_configurations");
        Require(tested.ValueKind == JsonValueKind.Array
            && tested.EnumerateArray().All(t => t.ValueKind == JsonValueKind.Object),
            "compatibility.tested_configurations must be a list of objects");

        var list = root.GetProperty("files");
        Require(list.ValueKind == JsonValueKind.Array && list.GetArrayLength() > 0,
            "files must be a non-empty list");
        Require(list.GetArrayLength() <= MaxEntries, "files exceeds the entry limit");
        var files = new List<ManifestFile>(list.GetArrayLength());
        long total = 0;
        foreach (var entry in list.EnumerateArray())
        {
            CheckKeys(entry, "files entry", "path", "size_bytes", "sha256");
            var path = Text(entry, "path");
            var size = Size(entry, "size_bytes", MaxFileSize);
            var hash = Text(entry, "sha256");
            Require(IsHex(hash, 64), "invalid sha256 in files");
            total += size;
            files.Add(new(path, size, hash));
        }
        Require(total <= MaxTotalSize, "expanded size exceeds the limit");

        CheckPathSet(files.Select(f => f.Path));
        for (int i = 1; i < files.Count; i++)
            Require(string.CompareOrdinal(files[i - 1].Path, files[i].Path) < 0, "files must be sorted by path");
        foreach (var file in files)
            Require(!ViolatesPackagePolicy(file.Path), $"'{file.Path}' is not allowed in the package");
        var listed = files.Select(f => f.Path).ToHashSet(StringComparer.Ordinal);
        var absent = RequiredFiles.Where(f => !listed.Contains(f)).Order(StringComparer.Ordinal).ToList();
        Require(absent.Count == 0, "required file(s) not in the package: " + string.Join(", ", absent));

        return new(version, channel, commit, tag, minimumManager, fileName, archiveHash, archiveSize, files);
    }

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new Invalid(message);
    }

    private static void CheckKeys(JsonElement value, string where, params string[] expected)
    {
        Require(value.ValueKind == JsonValueKind.Object, $"{where} must be an object");
        var names = value.EnumerateObject().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
        Require(expected.All(names.Contains), $"{where} is missing a field");
        Require(names.Count == expected.Length, $"{where} has an unknown field");
    }

    private static string Text(JsonElement owner, string name)
    {
        var value = owner.GetProperty(name);
        Require(value.ValueKind == JsonValueKind.String, $"{name} must be a string");
        return value.GetString()!;
    }

    /// <summary>Like Python's int: 1.0 and 1e0 are not integers.</summary>
    private static bool TryInteger(JsonElement value, out long number)
    {
        number = 0;
        return value.ValueKind == JsonValueKind.Number
            && value.GetRawText().IndexOfAny(['.', 'e', 'E']) < 0
            && value.TryGetInt64(out number);
    }

    private static long Size(JsonElement owner, string name, long limit)
    {
        Require(TryInteger(owner.GetProperty(name), out var size) && size >= 0 && size <= limit,
            $"invalid or oversized {name}");
        return size;
    }

    private static bool IsVersion(string value) => ProductVersion.TryParse(value, out _);

    private static bool IsHex(string value, int length) =>
        value.Length == length && value.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f');

    /// <summary>Why a name is unsafe or ambiguous on Windows, or null.</summary>
    internal static string? UnsafePathReason(string path)
    {
        if (path.Length == 0) return "empty name";
        if (path.Length > MaxPathLength) return "too long";
        if (path.Any(c => c is < ' ' or > '~')) return "only printable ASCII is supported";
        if (path.IndexOfAny(['\\', ':', '<', '>', '"', '|', '?', '*']) >= 0) return "character not allowed";
        if (path.StartsWith('/')) return "absolute path";
        foreach (var segment in path.Split('/'))
        {
            if (segment is "" or "." or "..") return "empty, \".\" or \"..\" segment";
            if (SafeFileSystem.IsAmbiguousName(segment)) return "segment ends with a dot or space";
            if (IsReservedName(segment)) return "reserved Windows device name";
        }
        return null;
    }

    /// <summary>A device name, with or without an extension.</summary>
    internal static bool IsReservedName(string segment) =>
        ReservedNames.Contains(segment.Split('.')[0].TrimEnd(' ').ToUpperInvariant());

    /// <summary>Why a set of names is unsafe or collides on Windows, or null. Shared with the archive check.</summary>
    internal static string? PathSetProblem(IEnumerable<string> paths)
    {
        try
        {
            CheckPathSet(paths);
            return null;
        }
        catch (Invalid e)
        {
            return e.Message;
        }
    }

    private static void CheckPathSet(IEnumerable<string> paths)
    {
        var files = new Dictionary<string, string>(StringComparer.Ordinal);
        var directories = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var path in paths)
        {
            var reason = UnsafePathReason(path);
            Require(reason is null, $"unsafe path: {reason}");
            var key = path.ToLowerInvariant();
            Require(files.TryAdd(key, path), $"duplicate or case-insensitive collision: '{path}'");
            var segments = path.Split('/');
            for (int i = 1; i < segments.Length; i++)
            {
                var parent = string.Join('/', segments[..i]);
                var parentKey = parent.ToLowerInvariant();
                if (!directories.TryAdd(parentKey, parent))
                    Require(directories[parentKey] == parent, $"case-insensitive directory collision: '{parent}'");
            }
        }
        Require(!files.Keys.Any(directories.ContainsKey), "file/directory conflict");
    }

    private static bool ViolatesPackagePolicy(string path)
    {
        var segments = path.Split('/');
        var lower = path.ToLowerInvariant();
        if (ExcludedRoots.Contains(segments[0]) || ExcludedFiles.Contains(path) || segments.Contains("__pycache__")
            || lower.EndsWith(".pyc", StringComparison.Ordinal) || lower.EndsWith(".pyo", StringComparison.Ordinal)
            || lower.EndsWith(".pyi", StringComparison.Ordinal))
            return true;
        if (segments.Length == 1) return !IncludedFiles.Contains(path);
        return !IncludedDirectories.Contains(segments[0])
            || segments.Any(s => ForbiddenSegments.Contains(s.ToLowerInvariant()));
    }
}
