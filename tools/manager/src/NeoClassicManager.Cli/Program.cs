using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;
using NeoClassicManager.Core;

// Diagnostic tool for development. Exit codes are listed in tools/manager/README.md.
//   0  done (read the report for what was found; "no stable release" is a normal result of check-updates)
//   1  failed or rejected: unreadable path, invalid catalog, release or package, file error, or cancelled
//   2  invalid input: wrong command line, or not an existing directory
//   3  prepare-package: there is no stable release this Manager may prepare
//   4  GitHub could not be checked: network, timeout or rate limit
const string Usage = """
    Usage: neo-classic-manager-cli inspect <directory> [--json]
           neo-classic-manager-cli check-updates [<directory>]
           neo-classic-manager-cli prepare-package [--keep]
           neo-classic-manager-cli verify-package <archive> <manifest> [--extract [--keep]]
           neo-classic-manager-cli --version
    Nothing is installed. No Forge directory is created, changed or executed. Packages are
    prepared below the temporary folder and removed again unless --keep is given.
    """;

Console.OutputEncoding = new UTF8Encoding(false);

if (args is ["--version"])
{
    Console.WriteLine(ManagerInfo.Version);
    return 0;
}
using var cancel = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) =>
{
    e.Cancel = true;
    cancel.Cancel();
};

return args switch
{
    ["inspect", var directory] => Inspect(directory, json: false),
    ["inspect", var directory, "--json"] => Inspect(directory, json: true),
    ["check-updates"] => await CheckUpdates(null),
    ["check-updates", var directory] => await CheckUpdates(directory),
    ["prepare-package"] => await PreparePackage(keep: false),
    ["prepare-package", "--keep"] => await PreparePackage(keep: true),
    ["verify-package", var archive, var manifest] => VerifyPackage(archive, manifest),
    ["verify-package", var archive, var manifest, "--extract"] => ExtractPackage(archive, manifest, keep: false),
    ["verify-package", var archive, var manifest, "--extract", "--keep"] => ExtractPackage(archive, manifest, keep: true),
    _ => Wrong(),
};

int Wrong()
{
    Console.Error.WriteLine(Usage);
    return 2;
}

int Inspect(string directory, bool json)
{
    var report = InstallationInspector.Inspect(directory, token: cancel.Token);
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
    return InspectionExit(report.Outcome);
}

static int InspectionExit(InspectionOutcome outcome) => outcome switch
{
    InspectionOutcome.Completed => 0,
    InspectionOutcome.InvalidInput => 2,
    _ => 1,
};

async Task<int> CheckUpdates(string? directory)
{
    InspectionReport? local = null;
    if (directory is not null)
    {
        local = InstallationInspector.Inspect(directory, token: cancel.Token);
        if (local.Outcome != InspectionOutcome.Completed)
        {
            Print(local);
            return InspectionExit(local.Outcome);
        }
    }

    using var transport = new GitHubTransport();
    var result = await new UpdateChecker(transport).CheckAsync(local, new ConsoleProgress(), cancel.Token);
    if (result.Value is not { } report) return Fail(result.Failure!);

    var engine = report.Engine;
    var manager = report.Manager;
    Console.WriteLine($"Engine:               {Words(engine.Status)}");
    if (local is not null) Console.WriteLine($"  installed:          {Safe(engine.InstalledVersion ?? "unknown or none")}");
    Console.WriteLine($"  stable:             {engine.StableVersion ?? "none published"}");
    if (engine.LocallyModified) Console.WriteLine("  local files:        differ from the local manifest");
    if (engine.StableVersion is not null)
        Console.WriteLine($"  can be prepared:    {(engine.EligibleForPreparation ? "yes" : "no")}");
    if (engine.ReleaseFailure is not null) Console.WriteLine($"  release check:      {FailureText(engine.ReleaseFailure)}");
    Console.WriteLine($"Manager {manager.CurrentVersion}:        {Words(manager.Status)}");
    Console.WriteLine($"  stable:             {manager.LatestVersion ?? "none published"}");
    if (manager.Download is not null) Console.WriteLine($"  download:           {manager.Download}");
    if (manager.ReleaseFailure is not null) Console.WriteLine($"  release check:      {FailureText(manager.ReleaseFailure)}");
    if (manager.Download is not null)
        Console.WriteLine("  A published file is not a verified one: the executable's content and publisher are unchecked.");

    var failures = new[] { engine.ReleaseFailure, manager.ReleaseFailure }
        .Where(f => f is not null && f.Kind != FailureKind.ManagerTooOld).ToList();
    return failures.Count == 0 ? 0 : failures.Max(f => ExitFor(f!.Kind));
}

async Task<int> PreparePackage(bool keep)
{
    using var transport = new GitHubTransport();
    var result = await new PackageService(transport).PrepareStableAsync(new ConsoleProgress(), cancel.Token);
    return result.Value is { } package ? Report(package, keep) : Fail(result.Failure!);
}

int VerifyPackage(string archive, string manifest)
{
    var result = EngineArchiveVerifier.VerifyFiles(archive, manifest, new ConsoleProgress(), cancel.Token);
    if (result.Value is not { } verified) return Fail(result.Failure!);
    Console.WriteLine($"Verified:             {verified.ArchiveFileName}");
    PrintManifest(verified);
    Console.WriteLine("Integrity only: this does not authenticate the publisher or make the package installable.");
    return 0;
}

int ExtractPackage(string archive, string manifest, bool keep)
{
    using var transport = new GitHubTransport(); // unused: local files need no network
    var result = new PackageService(transport).PrepareLocal(archive, manifest, new ConsoleProgress(), cancel.Token);
    return result.Value is { } package ? Report(package, keep) : Fail(result.Failure!);
}

int Report(PreparedPackage package, bool keep)
{
    Console.WriteLine($"Prepared:             {package.Manifest.ArchiveFileName}");
    Console.WriteLine($"  origin:             {(package.Origin == PackageOrigin.LocalFiles
        ? "local files (not an online installation package)" : "official stable release")}");
    PrintManifest(package.Manifest);
    Console.WriteLine($"  extracted files:    {Safe(package.ContentDirectory)}");
    if (keep)
    {
        package.Keep();
        Console.WriteLine($"Kept. Remove it yourself when done: {Safe(package.WorkDirectory)}");
        return 0;
    }
    if (package.Delete() is { } problem)
    {
        Console.Error.WriteLine($"Cleanup failed: {Safe(problem)}");
        return 1;
    }
    Console.WriteLine("Temporary files removed (use --keep to retain them).");
    return 0;
}

static void PrintManifest(ReleaseManifest m)
{
    Console.WriteLine($"  version:            {m.Version} (channel: {m.Channel})");
    Console.WriteLine($"  source commit:      {m.SourceCommit}");
    Console.WriteLine($"  files:              {m.Files.Count}");
    Console.WriteLine($"  expanded bytes:     {m.Files.Sum(f => f.SizeBytes)}");
    Console.WriteLine($"  archive sha256:     {m.ArchiveSha256}");
}

static int ExitFor(FailureKind kind) => kind switch
{
    FailureKind.NoStableRelease or FailureKind.ManagerTooOld => 3,
    FailureKind.NetworkUnavailable or FailureKind.Timeout or FailureKind.RateLimited => 4,
    _ => 1,
};

static int Fail(Failure failure)
{
    Console.Error.WriteLine(FailureText(failure));
    if (failure.Kind == FailureKind.UnsupportedCatalogSchema)
        Console.Error.WriteLine($"A newer Manager is needed: {OfficialRepository.ReleasesPage}");
    if (failure.CleanupError is not null) Console.Error.WriteLine($"Cleanup failed: {Safe(failure.CleanupError)}");
    return ExitFor(failure.Kind);
}

static string FailureText(Failure failure) => $"{failure.Kind}: {Safe(failure.Detail)}"
    + (failure.RetryAfter is { } at ? $" (retry after {at:yyyy-MM-dd HH:mm:ss} UTC)" : "");

static string Words(Enum value) => string.Concat(value.ToString().Select((c, i) =>
    i > 0 && char.IsUpper(c) ? " " + char.ToLowerInvariant(c) : c.ToString()));

// Names and metadata come from disk or the network; keep them from driving the terminal.
static string Safe(string? value) =>
    value is null ? "-" : string.Concat(value.Select(c => char.IsControl(c) ? '?' : c));

static void Print(InspectionReport report)
{
    const int shown = 10;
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

/// <summary>Stages and, for long transfers, occasional counts on standard error.</summary>
sealed class ConsoleProgress : IProgress<OperationProgress>
{
    private OperationStage? _stage;

    public void Report(OperationProgress value)
    {
        if (value.Stage == _stage) return;
        _stage = value.Stage;
        var size = value.BytesTotal is { } bytes ? $" ({bytes} bytes)"
            : value.FilesTotal is { } files ? $" ({files} files)" : "";
        Console.Error.WriteLine($"... {value.Stage}{size}");
    }
}
