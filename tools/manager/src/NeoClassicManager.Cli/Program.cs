using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;
using NeoClassicManager.Core;

// Diagnostic tool for development. Exit codes:
//   0  the directory was inspected (read the report for what was found)
//   1  inspection failed: redirected or unreadable path, or cancelled
//   2  invalid input: wrong command line, or not an existing directory
const string Usage = """
    Usage: neo-classic-manager-cli inspect <directory> [--json]
           neo-classic-manager-cli --version
    Read-only: nothing in the directory is created, changed or executed.
    """;

Console.OutputEncoding = new UTF8Encoding(false);

if (args is ["--version"])
{
    Console.WriteLine(ManagerInfo.Version);
    return 0;
}
bool json = args.Length == 3 && args[2] == "--json";
if (args.Length < 2 || args[0] != "inspect" || (args.Length > 2 && !json))
{
    Console.Error.WriteLine(Usage);
    return 2;
}

using var cancel = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) =>
{
    e.Cancel = true;
    cancel.Cancel();
};

var report = InstallationInspector.Inspect(args[1], token: cancel.Token);

if (json)
{
    var options = new JsonSerializerOptions
    {
        WriteIndented = true,
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        Converters = { new JsonStringEnumConverter() },
    };
    Console.WriteLine(JsonSerializer.Serialize(report, options));
}
else
{
    Print(report);
}

return report.Outcome switch
{
    InspectionOutcome.Completed => 0,
    InspectionOutcome.InvalidInput => 2,
    _ => 1,
};

static void Print(InspectionReport report)
{
    const int shown = 10;
    // Names and metadata come from disk; keep them from driving the terminal.
    static string Safe(string? value) =>
        value is null ? "-" : string.Concat(value.Select(c => char.IsControl(c) ? '?' : c));
    static void Line(string label, object? value, int indent = 0) =>
        Console.WriteLine($"{new string(' ', indent)}{(label + ":").PadRight(22 - indent)}{Safe(value?.ToString())}");

    Line("Manager version", report.ManagerVersion);
    Line("Inspection", report.Outcome);
    if (report.Forge is { } forge)
    {
        Line("Selected path", forge.SelectedPath);
        Line("Forge layout", forge.Layout);
        Line("Forge structure", forge.Structure);
        Line("Compatibility", forge.Compatibility);
        Line("WebUI root", forge.WebUiRoot);
        Line("Wrapper root", forge.WrapperRoot);
        Line("Extensions", forge.ExtensionsDirectory);
        if (forge.VersionHint is not null || forge.ReleaseHint is not null)
            Line("Forge version hint", $"{forge.VersionHint} {forge.ReleaseHint}".Trim());
        if (forge.OriginHint is not null) Line("Forge origin hint", forge.OriginHint);
    }
    Line("Deforum", report.Deforum);
    foreach (var c in report.Candidates)
    {
        Console.WriteLine();
        Line("Candidate", c.Path);
        Line("Identity", c.Identity, 2);
        Line("Confidence", c.Confidence, 2);
        Line("Structure", c.Structure, 2);
        Line("Version", c.Version is null ? "unknown" : $"{c.Version} (from {c.VersionSource})", 2);
        Line("Disabled", c.Disabled?.ToString() ?? "not determined", 2);
        if (c.GitOrigin is not null) Line("Git origin", c.GitOrigin, 2);
        if (c.DeployedCommit is not null) Line("Deployed commit", c.DeployedCommit, 2);
        if (c.Release is { } r) Line("Release metadata", $"{r.ReleaseTag}, {r.Channel}, {r.Files} files", 2);
        if (c.MissingMarkers.Count > 0) Line("Missing markers", string.Join(", ", c.MissingMarkers), 2);
        var i = c.Integrity;
        Line("Integrity", i.State, 2);
        if (i.ManagedFiles > 0) Line("Managed files", $"{i.MatchingFiles} of {i.ManagedFiles} match", 2);
        foreach (var group in i.Findings.GroupBy(f => f.State))
        {
            Line(group.Key.ToString(), group.Count(), 2);
            foreach (var f in group.Take(shown)) Console.WriteLine($"      {Safe(f.Path)}");
        }
        if (i.UnmanagedFiles.Count > 0)
        {
            Line("Unmanaged", i.UnmanagedFiles.Count, 2);
            foreach (var f in i.UnmanagedFiles.Take(shown)) Console.WriteLine($"      {Safe(f)}");
        }
        if (i.CacheFiles > 0) Line("Python cache files", i.CacheFiles, 2);
    }
    foreach (var p in report.PartialMatches)
    {
        Console.WriteLine();
        Line("Partial match", p.Path);
        Line("Evidence", string.Join(", ", p.Evidence), 2);
    }
    Console.WriteLine();
    if (report.CanonicalTarget is { } target)
    {
        Line("Canonical target", target.Path);
        Line("Target state", target.State, 2);
    }
    Line("Ready for planning", report.ReadyForPlanning ? "yes (advisory)" : "no");
    if (report.Diagnostics.Count == 0) return;
    Console.WriteLine("Diagnostics:");
    foreach (var d in report.Diagnostics.OrderByDescending(d => d.Severity))
    {
        Console.WriteLine($"  [{d.Severity}] {d.Code}: {Describe(d.Code)}");
        if (d.Path is not null) Console.WriteLine($"      {Safe(d.Path)}");
        if (d.Detail is not null) Console.WriteLine($"      {Safe(d.Detail)}");
    }
}

static string Describe(DiagnosticCode code) => code switch
{
    DiagnosticCode.InvalidPath => "not a usable directory path",
    DiagnosticCode.PathNotFound => "the directory does not exist",
    DiagnosticCode.PathNotDirectory => "this is a file, not a directory",
    DiagnosticCode.PathAccessDenied => "access denied",
    DiagnosticCode.PathUnreadable => "could not be read completely",
    DiagnosticCode.RedirectedPath => "a junction, link or other reparse point is in the way; it is not followed",
    DiagnosticCode.NetworkPath => "network locations are not supported for installation",
    DiagnosticCode.Cancelled => "inspection was cancelled",
    DiagnosticCode.ForgeNotRecognized => "no Forge installation found here",
    DiagnosticCode.ForgePartialStructure => "only part of a Forge installation found",
    DiagnosticCode.GenericWebUi => "a Stable Diffusion WebUI without Forge markers",
    DiagnosticCode.AmbiguousForgeLayout => "both this directory and its webui folder look like Forge",
    DiagnosticCode.ExtensionsDirectoryMissing => "there is no extensions directory",
    DiagnosticCode.ExtensionsPathNotDirectory => "the extensions path is not a directory",
    DiagnosticCode.EnumerationLimitReached => "too many entries to examine",
    DiagnosticCode.ExtensionUnreadable => "cannot be read, so it cannot be ruled out",
    DiagnosticCode.ExtensionRedirected => "redirected or ambiguously named; not followed",
    DiagnosticCode.PartialDeforumMatch => "looks like part of a Deforum installation",
    DiagnosticCode.MultipleDeforumCandidates => "more than one Deforum installation",
    DiagnosticCode.CanonicalTargetUnrelated => "the installation folder is occupied by something else",
    DiagnosticCode.CanonicalTargetUncertain => "the installation folder cannot be examined",
    DiagnosticCode.ContentTooLarge => "file too large to examine",
    DiagnosticCode.InvalidVersionFile => "VERSION is not a readable N.NNN version",
    DiagnosticCode.InvalidDeployMetadata => "deployment metadata is not usable",
    DiagnosticCode.InvalidReleaseManifest => "release manifest is not valid",
    DiagnosticCode.InvalidGitConfig => "Git configuration could not be read",
    DiagnosticCode.GitPointerNotFollowed => "Git data is stored elsewhere and was not followed",
    DiagnosticCode.InvalidWebUiConfig => "WebUI config.json could not be read",
    DiagnosticCode.ProvenanceConflict => "provenance information contradicts itself",
    DiagnosticCode.VersionMismatch => "VERSION differs from the release manifest",
    DiagnosticCode.InventoryIncomplete => "the installation could not be listed completely",
    _ => code.ToString(),
};
