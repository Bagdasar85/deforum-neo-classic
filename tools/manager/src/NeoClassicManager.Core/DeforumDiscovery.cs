using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace NeoClassicManager.Core;

public enum DeforumIdentity
{
    UnknownProvenance,
    NeoClassicRelease,
    NeoClassicDevelopment,
    NeoClassicSource,
    NeoClassicProbable,
    KnownUpstream,
    ThirdParty,
    ConflictingProvenance,
}

public enum CandidateStructure { Complete, Damaged }

/// <summary>Nothing on disk is authenticated, so there is no "verified" level.</summary>
public enum ProvenanceConfidence { None, Heuristic, LocalMetadata }

public enum VersionSource { None, ReleaseManifest, VersionFile }

public sealed record ReleaseSummary(
    string Version, string Channel, string SourceCommit, string ReleaseTag, string MinimumManagerVersion, int Files);

public sealed record DeforumCandidate(
    string Path,
    string DirectoryName,
    DeforumIdentity Identity,
    ProvenanceConfidence Confidence,
    CandidateStructure Structure,
    string? Version,
    VersionSource VersionSource,
    bool? Disabled,
    string? GitOrigin,
    string? DeployedCommit,
    ReleaseSummary? Release,
    IReadOnlyList<string> Evidence,
    IReadOnlyList<string> MissingMarkers,
    IntegrityReport Integrity);

/// <summary>Something that looks like part of a Deforum installation but not enough to identify one.</summary>
public sealed record PartialMatch(string Path, string DirectoryName, IReadOnlyList<string> Evidence);

internal static class DeforumDiscovery
{
    public const string NeoClassicRepository = "Bagdasar85/deforum-neo-classic";
    public const string UpstreamRepository = "Tok/sd-forge-deforum";
    private const string DeployTool = "tools/deployment/Deploy-Deforum.ps1";

    private static readonly string[] PrimaryMarkers =
    [
        "scripts/deforum.py",
        "scripts/deforum_helpers/args.py",
        "scripts/deforum_helpers/render.py",
        "scripts/deforum_helpers/settings.py",
    ];

    private static readonly string[] SupportingMarkers =
    [
        "scripts/deforum_helpers/run_deforum.py",
        "scripts/deforum_extend_paths.py",
    ];

    private const int MaxSource = 512 * 1024;
    private const int MaxSmallFile = 64 * 1024;

    private sealed record DeployInfo(string Sha, string? Tool, string? ReleaseTag);

    /// <summary>
    /// Examines one immediate child of the extensions directory. Both results are null for an unrelated
    /// extension; unreadable or redirected marker paths are reported so that uncertainty is not mistaken for absence.
    /// </summary>
    public static (DeforumCandidate? Candidate, PartialMatch? Partial) Examine(
        string directory, InspectionLimits limits, List<Diagnostic> diagnostics, CancellationToken token)
    {
        var name = System.IO.Path.GetFileName(directory);
        var evidence = new List<string>();
        var missing = new List<string>();
        var uncertain = new List<(string Path, EntryKind Kind)>();

        bool Has(string relative)
        {
            var kind = SafeFileSystem.ProbeBelow(directory, relative, out var offending);
            if (SafeFileSystem.IsUncertain(kind) && uncertain.All(u => u.Path != offending))
                uncertain.Add((offending, kind));
            return kind == EntryKind.File;
        }

        string? Read(string relative)
        {
            if (!Has(relative)) return null;
            var status = SafeFileSystem.ReadBounded(directory, relative, MaxSource, out var data);
            if (status == ReadStatus.Ok) return Encoding.UTF8.GetString(data);
            diagnostics.Add(new(status == ReadStatus.TooLarge
                ? DiagnosticCode.ContentTooLarge : DiagnosticCode.ExtensionUnreadable,
                status == ReadStatus.TooLarge ? DiagnosticSeverity.Warning : DiagnosticSeverity.Blocking,
                System.IO.Path.Combine(directory, relative)));
            return null;
        }

        int primary = 0;
        foreach (var marker in PrimaryMarkers)
        {
            if (Has(marker)) { primary++; evidence.Add(marker); }
            else missing.Add(marker);
        }
        int supporting = 0;
        foreach (var marker in SupportingMarkers)
            if (Has(marker)) { supporting++; evidence.Add(marker); }

        int content = 0;
        if (Read("preload.py") is { } preload && Regex.IsMatch(preload, @"add_argument\(\s*[""']--deforum-"))
        {
            content++;
            evidence.Add("content: Deforum command-line options in preload.py");
        }
        bool registersUi = Read("scripts/deforum.py") is { } entry
            && (entry.Contains("deforum_sys_extend", StringComparison.Ordinal)
                || (entry.Contains("on_ui_tabs", StringComparison.Ordinal)
                    && entry.Contains("deforum_helpers", StringComparison.Ordinal)));
        registersUi |= Read("scripts/deforum_helpers/ui_right.py") is { } ui
            && Regex.IsMatch(ui, @"[""']Deforum[""']\s*,\s*[""']deforum_interface[""']");
        if (registersUi)
        {
            content++;
            evidence.Add("content: Deforum UI registration");
        }

        var release = ReadManifest(directory, diagnostics, out var hasManifestFile);
        var deploy = ReadDeployInfo(directory, diagnostics, out var hasDeployFile);
        if (hasManifestFile) evidence.Add(".deforum-release.json");
        if (hasDeployFile) evidence.Add(".deforum-deploy.json");

        bool family = release is not null
            || primary == PrimaryMarkers.Length
            || (primary >= 2 && content >= 1)
            || (primary >= 3 && supporting >= 1);
        bool partial = !family && evidence.Count > 0;

        // Reported for unrelated-looking extensions too: what cannot be read cannot be ruled out.
        foreach (var (path, kind) in uncertain)
            diagnostics.Add(new(kind == EntryKind.ReparsePoint
                ? DiagnosticCode.ExtensionRedirected : DiagnosticCode.ExtensionUnreadable,
                DiagnosticSeverity.Blocking, path));

        if (partial)
        {
            diagnostics.Add(new(DiagnosticCode.PartialDeforumMatch, DiagnosticSeverity.Blocking, directory));
            return (null, new PartialMatch(directory, name, evidence));
        }
        if (!family) return (null, null);

        var remotes = GitMetadata.ReadRemotes(directory, diagnostics);
        var origin = remotes.FirstOrDefault(r => r.Name == "origin");
        var versionFile = ReadVersionFile(directory, diagnostics);
        var (identity, confidence) = Classify(
            directory, release, deploy, remotes, versionFile is not null,
            Has("scripts/deforum_helpers/ui_overview.py"), diagnostics);

        if (release is not null && versionFile is not null && versionFile != release.Version)
            diagnostics.Add(new(DiagnosticCode.VersionMismatch, DiagnosticSeverity.Warning, directory,
                $"VERSION {versionFile}, manifest {release.Version}"));

        var integrity = release is not null
            ? IntegrityInspector.Inspect(directory, release, limits, token)
            : IntegrityReport.NotChecked(
                hasManifestFile ? IntegrityState.InspectionFailed : IntegrityState.Unverified);
        if (release is not null && !integrity.InventoryComplete)
            diagnostics.Add(new(DiagnosticCode.InventoryIncomplete, DiagnosticSeverity.Blocking, directory));
        foreach (var finding in integrity.Findings.Where(f => f.State is FileState.UnsafePath or FileState.Unreadable))
            diagnostics.Add(new(finding.State == FileState.UnsafePath
                ? DiagnosticCode.ExtensionRedirected : DiagnosticCode.ExtensionUnreadable,
                DiagnosticSeverity.Blocking,
                System.IO.Path.Combine(directory, finding.Path.TrimEnd('/').Replace('/', '\\'))));

        var candidate = new DeforumCandidate(
            directory, name, identity, confidence,
            primary == PrimaryMarkers.Length ? CandidateStructure.Complete : CandidateStructure.Damaged,
            release?.Version ?? versionFile,
            release is not null ? VersionSource.ReleaseManifest
                : versionFile is not null ? VersionSource.VersionFile : VersionSource.None,
            Disabled: null,
            origin?.Url,
            deploy?.Sha,
            release is null ? null : new(release.Version, release.Channel, release.SourceCommit,
                release.ReleaseTag, release.MinimumManagerVersion, release.Files.Count),
            evidence, missing, integrity);
        return (candidate, null);
    }

    private static (DeforumIdentity, ProvenanceConfidence) Classify(
        string directory, ReleaseManifest? release, DeployInfo? deploy, IReadOnlyList<GitRemote> remotes,
        bool hasVersion, bool hasOverview, List<Diagnostic> diagnostics)
    {
        // "origin" decides; a fork's additional "upstream" remote is normal and says nothing about the files.
        var relevant = remotes.Where(r => r.Name == "origin").ToList();
        if (relevant.Count == 0) relevant = remotes.ToList();
        var repositories = relevant
            .Select(r => GitMetadata.GitHubRepository(r.Url) ?? (GitMetadata.IsNetworkRemote(r.Url) ? r.Url : null))
            .OfType<string>().Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        string? repository = repositories.Count == 1 ? repositories[0] : null;
        bool isNeo = string.Equals(repository, NeoClassicRepository, StringComparison.OrdinalIgnoreCase);
        bool isUpstream = string.Equals(repository, UpstreamRepository, StringComparison.OrdinalIgnoreCase);
        bool neoDeploy = deploy?.Tool == DeployTool;

        var conflicts = new List<string>();
        if (repositories.Count > 1) conflicts.Add("Git remotes name different repositories");
        if ((release is not null || neoDeploy) && repository is not null && !isNeo)
            conflicts.Add($"Neo Classic metadata, but the Git remote is {repository}");
        if (release is not null && deploy is not null)
        {
            if (!release.SourceCommit.StartsWith(deploy.Sha, StringComparison.OrdinalIgnoreCase))
                conflicts.Add("deployment and release metadata name different commits");
            if (deploy.ReleaseTag is not null && deploy.ReleaseTag != release.ReleaseTag)
                conflicts.Add("deployment and release metadata name different release tags");
        }
        if (conflicts.Count > 0)
        {
            diagnostics.Add(new(DiagnosticCode.ProvenanceConflict, DiagnosticSeverity.Blocking, directory,
                string.Join("; ", conflicts)));
            return (DeforumIdentity.ConflictingProvenance, ProvenanceConfidence.None);
        }

        const ProvenanceConfidence local = ProvenanceConfidence.LocalMetadata;
        if (release is not null) return (DeforumIdentity.NeoClassicRelease, local);
        if (neoDeploy) return (DeforumIdentity.NeoClassicDevelopment, local);
        if (isNeo) return (DeforumIdentity.NeoClassicSource, local);
        if (isUpstream) return (DeforumIdentity.KnownUpstream, local);
        if (repository is not null) return (DeforumIdentity.ThirdParty, local);
        // VERSION alone proves nothing; together with the Neo Classic overview module it is only a likelihood.
        if (hasVersion && hasOverview)
            return (DeforumIdentity.NeoClassicProbable, ProvenanceConfidence.Heuristic);
        return (DeforumIdentity.UnknownProvenance, ProvenanceConfidence.None);
    }

    private static string? ReadVersionFile(string directory, List<Diagnostic> diagnostics)
    {
        var status = SafeFileSystem.ReadBounded(directory, "VERSION", MaxSmallFile, out var data);
        if (status == ReadStatus.Missing) return null;
        if (status == ReadStatus.Ok)
        {
            var text = Encoding.UTF8.GetString(data).TrimStart('\uFEFF').Trim();
            if (ProductVersion.TryParse(text, out _)) return text;
        }
        diagnostics.Add(new(DiagnosticCode.InvalidVersionFile, DiagnosticSeverity.Warning,
            System.IO.Path.Combine(directory, "VERSION")));
        return null;
    }

    private static ReleaseManifest? ReadManifest(string directory, List<Diagnostic> diagnostics, out bool present)
    {
        const string name = ".deforum-release.json";
        var status = SafeFileSystem.ReadBounded(directory, name, ReleaseManifest.MaxManifestSize, out var data);
        present = status != ReadStatus.Missing;
        if (!present) return null;
        string? error = status.ToString();
        if (status == ReadStatus.Ok && ReleaseManifest.TryParse(data, out var manifest, out error)) return manifest;
        diagnostics.Add(new(DiagnosticCode.InvalidReleaseManifest, DiagnosticSeverity.Warning,
            System.IO.Path.Combine(directory, name), error));
        return null;
    }

    private static DeployInfo? ReadDeployInfo(string directory, List<Diagnostic> diagnostics, out bool present)
    {
        const string name = ".deforum-deploy.json";
        var status = SafeFileSystem.ReadBounded(directory, name, MaxSmallFile, out var data);
        present = status != ReadStatus.Missing;
        if (!present) return null;
        if (status == ReadStatus.Ok)
        {
            try
            {
                using var document = JsonDocument.Parse(Encoding.UTF8.GetString(data).TrimStart('\uFEFF'),
                    new JsonDocumentOptions { AllowDuplicateProperties = false });
                var root = document.RootElement;
                string? Text(string key) =>
                    root.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
                if (root.ValueKind == JsonValueKind.Object && Text("sha") is { Length: >= 7 and <= 64 } sha
                    && sha.All(char.IsAsciiHexDigit))
                    return new(sha, Text("tool"), Text("releaseTag"));
            }
            catch (Exception e) when (e is JsonException or InvalidOperationException) { }
        }
        diagnostics.Add(new(DiagnosticCode.InvalidDeployMetadata, DiagnosticSeverity.Warning,
            System.IO.Path.Combine(directory, name)));
        return null;
    }
}
