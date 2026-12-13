using System.Text;
using System.Text.Json;

namespace NeoClassicManager.Core;

public sealed record InspectionLimits
{
    public int MaxExtensions { get; init; } = 1000;
    public int MaxInventoryEntries { get; init; } = 20000;
    public int MaxDepth { get; init; } = 32;
}

public enum InspectionOutcome { Completed, InvalidInput, Failed }

public enum DeforumState { NotInspected, NotDetected, Single, Multiple, Uncertain }

public enum CanonicalTargetState
{
    Absent,
    OccupiedByDetected,
    OccupiedByOtherCandidate,
    OccupiedByUnrelated,
    Uncertain,
}

public sealed record CanonicalTarget(string Path, CanonicalTargetState State);

/// <summary>An advisory snapshot. Anything that modifies files must inspect again immediately before doing so.</summary>
/// <param name="ReadyForPlanning">
/// Discovery was unambiguous enough to plan an installation. It is not a compatibility or safety guarantee.
/// </param>
public sealed record InspectionReport(
    string ManagerVersion,
    InspectionOutcome Outcome,
    ForgeInfo? Forge,
    DeforumState Deforum,
    IReadOnlyList<DeforumCandidate> Candidates,
    IReadOnlyList<PartialMatch> PartialMatches,
    CanonicalTarget? CanonicalTarget,
    bool ReadyForPlanning,
    IReadOnlyList<Diagnostic> Diagnostics);

/// <summary>Read-only inspection of one user-selected directory. It creates, changes and executes nothing.</summary>
public static class InstallationInspector
{
    private const int MaxWebUiConfig = 4 * 1024 * 1024;

    public static InspectionReport Inspect(
        string selectedPath, InspectionLimits? limits = null, CancellationToken token = default)
    {
        limits ??= new();
        var diagnostics = new List<Diagnostic>();

        var path = Normalize(selectedPath);
        if (path is null)
        {
            diagnostics.Add(new(DiagnosticCode.InvalidPath, DiagnosticSeverity.Blocking, selectedPath));
            return Stopped(InspectionOutcome.InvalidInput, diagnostics);
        }

        bool network = IsNetworkPath(path);
        if (network) diagnostics.Add(new(DiagnosticCode.NetworkPath, DiagnosticSeverity.Blocking, path));

        var kind = SafeFileSystem.ProbeFromRoot(path, out var offending);
        if (kind != EntryKind.Directory)
        {
            var (code, outcome) = kind switch
            {
                EntryKind.Missing => (DiagnosticCode.PathNotFound, InspectionOutcome.InvalidInput),
                EntryKind.File => (DiagnosticCode.PathNotDirectory, InspectionOutcome.InvalidInput),
                EntryKind.Invalid => (DiagnosticCode.InvalidPath, InspectionOutcome.InvalidInput),
                EntryKind.ReparsePoint => (DiagnosticCode.RedirectedPath, InspectionOutcome.Failed),
                EntryKind.AccessDenied => (DiagnosticCode.PathAccessDenied, InspectionOutcome.Failed),
                _ => (DiagnosticCode.PathUnreadable, InspectionOutcome.Failed),
            };
            diagnostics.Add(new(code, DiagnosticSeverity.Blocking, offending));
            return Stopped(outcome, diagnostics);
        }

        ForgeInfo? forge = null;
        var candidates = new List<DeforumCandidate>();
        var partials = new List<PartialMatch>();
        var state = DeforumState.NotInspected;
        CanonicalTarget? target = null;
        var completed = InspectionOutcome.Completed;
        try
        {
            token.ThrowIfCancellationRequested();
            forge = ForgeDiscovery.Discover(path, network, diagnostics);
            if (forge.ExtensionsDirectory is { } extensions)
            {
                var examined = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                var scanned = Scan(extensions, limits, candidates, partials, examined, diagnostics, token);
                ReadDisabledState(forge.WebUiRoot!, candidates, diagnostics);
                state = candidates.Count > 1 ? DeforumState.Multiple
                    : candidates.Count == 1 ? DeforumState.Single
                    : scanned && partials.Count == 0 ? DeforumState.NotDetected
                    : DeforumState.Uncertain;
                if (candidates.Count > 1)
                    diagnostics.Add(new(DiagnosticCode.MultipleDeforumCandidates, DiagnosticSeverity.Blocking,
                        extensions));
                target = Target(extensions, examined, candidates, partials, diagnostics);
            }
            token.ThrowIfCancellationRequested();
        }
        catch (OperationCanceledException)
        {
            diagnostics.Add(new(DiagnosticCode.Cancelled, DiagnosticSeverity.Blocking, path));
            completed = InspectionOutcome.Failed;
        }

        bool ready = completed == InspectionOutcome.Completed
            && forge is { Structure: ForgeStructure.Recognized }
            && state is DeforumState.NotDetected or DeforumState.Single
            && target is { State: CanonicalTargetState.Absent or CanonicalTargetState.OccupiedByDetected }
            && diagnostics.All(d => d.Severity != DiagnosticSeverity.Blocking);

        return new(ManagerInfo.Version, completed, forge, state, candidates, partials, target, ready,
            diagnostics.Distinct().ToList());
    }

    private static InspectionReport Stopped(InspectionOutcome outcome, List<Diagnostic> diagnostics) =>
        new(ManagerInfo.Version, outcome, null, DeforumState.NotInspected, [], [], null, false, diagnostics);

    /// <summary>Full path without a trailing separator, or null for input that is not a usable directory path.</summary>
    internal static string? Normalize(string? input)
    {
        if (string.IsNullOrWhiteSpace(input) || input.Length > 32767 || input.Any(char.IsControl)) return null;
        var slashes = input.Replace('/', '\\');
        if (slashes.StartsWith(@"\\?\", StringComparison.Ordinal)
            || slashes.StartsWith(@"\\.\", StringComparison.Ordinal)) return null; // device namespace
        try
        {
            var full = System.IO.Path.GetFullPath(input);
            var root = System.IO.Path.GetPathRoot(full) ?? "";
            var rest = full[root.Length..];
            if (rest.IndexOfAny([':', '*', '?', '"', '<', '>', '|']) >= 0) return null;
            if (rest.Split('\\', '/').Any(s => s.Length > 255)) return null;
            return System.IO.Path.TrimEndingDirectorySeparator(full);
        }
        catch (Exception e) when (e is ArgumentException or PathTooLongException or NotSupportedException)
        {
            return null;
        }
    }

    private static bool IsNetworkPath(string path)
    {
        if (path.StartsWith(@"\\", StringComparison.Ordinal)) return true;
        try
        {
            var root = System.IO.Path.GetPathRoot(path);
            return !string.IsNullOrEmpty(root) && new DriveInfo(root).DriveType == DriveType.Network;
        }
        catch (Exception e) when (e is ArgumentException or IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    /// <summary>
    /// False when the extensions directory could not be examined completely.
    /// <paramref name="examined"/> receives the names of the children that were.
    /// </summary>
    private static bool Scan(
        string extensions, InspectionLimits limits, List<DeforumCandidate> candidates,
        List<PartialMatch> partials, HashSet<string> examined, List<Diagnostic> diagnostics,
        CancellationToken token)
    {
        switch (SafeFileSystem.Probe(extensions))
        {
            case EntryKind.Directory:
                break;
            case EntryKind.Missing:
                diagnostics.Add(new(DiagnosticCode.ExtensionsDirectoryMissing, DiagnosticSeverity.Warning, extensions));
                return true;
            case EntryKind.File:
                diagnostics.Add(new(DiagnosticCode.ExtensionsPathNotDirectory, DiagnosticSeverity.Blocking,
                    extensions));
                return false;
            case EntryKind.ReparsePoint:
                diagnostics.Add(new(DiagnosticCode.RedirectedPath, DiagnosticSeverity.Blocking, extensions));
                return false;
            default:
                diagnostics.Add(new(DiagnosticCode.PathAccessDenied, DiagnosticSeverity.Blocking, extensions));
                return false;
        }

        var entries = new List<FileSystemInfo>();
        bool complete = SafeFileSystem.TryList(extensions, limits.MaxExtensions, token, entries);
        if (!complete)
            diagnostics.Add(new(entries.Count >= limits.MaxExtensions
                ? DiagnosticCode.EnumerationLimitReached : DiagnosticCode.PathAccessDenied,
                DiagnosticSeverity.Blocking, extensions));

        foreach (var entry in entries.OrderBy(e => e.Name, StringComparer.OrdinalIgnoreCase))
        {
            token.ThrowIfCancellationRequested();
            if ((entry.Attributes & FileAttributes.ReparsePoint) != 0
                || SafeFileSystem.IsAmbiguousName(entry.Name))
            {
                diagnostics.Add(new(DiagnosticCode.ExtensionRedirected, DiagnosticSeverity.Blocking, entry.FullName));
                complete = false;
                continue;
            }
            if ((entry.Attributes & FileAttributes.Directory) == 0) continue;

            int before = diagnostics.Count;
            var (candidate, partial) = DeforumDiscovery.Examine(entry.FullName, limits, diagnostics, token);
            if (candidate is not null) candidates.Add(candidate);
            if (partial is not null) partials.Add(partial);
            bool unclear = diagnostics.Skip(before).Any(d => d.Code is DiagnosticCode.ExtensionUnreadable
                or DiagnosticCode.ExtensionRedirected);
            if (!unclear) examined.Add(entry.Name);
            else if (candidate is null) complete = false;
        }
        return complete;
    }

    /// <summary>A disabled installation is still installed; this is information only.</summary>
    private static void ReadDisabledState(
        string webUi, List<DeforumCandidate> candidates, List<Diagnostic> diagnostics)
    {
        var status = SafeFileSystem.ReadBounded(webUi, "config.json", MaxWebUiConfig, out var data);
        if (status == ReadStatus.Missing) return;
        try
        {
            if (status != ReadStatus.Ok) throw new JsonException(status.ToString());
            using var document = JsonDocument.Parse(Encoding.UTF8.GetString(data).TrimStart('\uFEFF'));
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object) throw new JsonException("not an object");
            bool all = root.TryGetProperty("disable_all_extensions", out var mode)
                && mode.ValueKind == JsonValueKind.String && mode.GetString() is "all" or "extra";
            var disabled = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (root.TryGetProperty("disabled_extensions", out var list) && list.ValueKind == JsonValueKind.Array)
                foreach (var item in list.EnumerateArray())
                    if (item.ValueKind == JsonValueKind.String) disabled.Add(item.GetString()!);
            for (int i = 0; i < candidates.Count; i++)
                candidates[i] = candidates[i] with
                {
                    Disabled = all || disabled.Contains(candidates[i].DirectoryName),
                };
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException)
        {
            diagnostics.Add(new(DiagnosticCode.InvalidWebUiConfig, DiagnosticSeverity.Warning,
                System.IO.Path.Combine(webUi, "config.json"), e.Message));
        }
    }

    private static CanonicalTarget Target(
        string extensions, HashSet<string> examined, List<DeforumCandidate> candidates,
        List<PartialMatch> partials, List<Diagnostic> diagnostics)
    {
        var path = System.IO.Path.Combine(extensions, ReleaseManifest.InstallDirectory);
        var kind = SafeFileSystem.ProbeBelow(extensions, ReleaseManifest.InstallDirectory, out _);
        bool IsTarget(string other) => SafeFileSystem.SamePath(other, path);

        CanonicalTargetState state;
        if (SafeFileSystem.IsUncertain(kind) || SafeFileSystem.IsUncertain(SafeFileSystem.Probe(extensions)))
            state = CanonicalTargetState.Uncertain;
        else if (kind == EntryKind.Missing)
            state = CanonicalTargetState.Absent;
        else if (candidates.Any(c => IsTarget(c.Path)))
            state = candidates.Count == 1
                ? CanonicalTargetState.OccupiedByDetected : CanonicalTargetState.OccupiedByOtherCandidate;
        else if (partials.Any(p => IsTarget(p.Path)))
            state = CanonicalTargetState.OccupiedByOtherCandidate;
        else if (kind == EntryKind.Directory && !examined.Contains(ReleaseManifest.InstallDirectory))
            state = CanonicalTargetState.Uncertain; // whatever it holds has not been seen
        else
            state = CanonicalTargetState.OccupiedByUnrelated;

        if (state == CanonicalTargetState.OccupiedByUnrelated)
            diagnostics.Add(new(DiagnosticCode.CanonicalTargetUnrelated, DiagnosticSeverity.Blocking, path));
        if (state == CanonicalTargetState.Uncertain)
            diagnostics.Add(new(DiagnosticCode.CanonicalTargetUncertain, DiagnosticSeverity.Blocking, path));
        return new(path, state);
    }
}
