using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;
using NeoClassicManager.Core;

// Diagnostic tool for development. Exit codes are listed in tools/manager/README.md.
//   0  done (read the report for what was found; "no stable release" is a normal result of check-updates)
//   1  failed or rejected: unreadable path, invalid catalog, release or package, blocked plan, file error,
//      or cancelled
//   2  invalid input: wrong command line, or not an existing directory
//   3  prepare-package: there is no stable release this Manager may prepare
//   4  GitHub could not be checked: network, timeout or rate limit
const string Usage = """
    Usage: neo-classic-manager-cli inspect <directory> [--json]
           neo-classic-manager-cli check-updates [<directory>]
           neo-classic-manager-cli prepare-package [--keep]
           neo-classic-manager-cli verify-package <archive> <manifest> [--extract [--keep]]
           neo-classic-manager-cli plan-install <directory> <archive> <manifest> [--no-full-backup] [--json]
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
    ["plan-install", var directory, var archive, var manifest, .. var rest]
        when rest.All(o => o is "--no-full-backup" or "--json") && rest.Distinct().Count() == rest.Length
        => PlanInstall(directory, archive, manifest, !rest.Contains("--no-full-backup"), rest.Contains("--json")),
    _ => Wrong(),
};

int Wrong()
{
    Console.Error.WriteLine(Usage);
    return 2;
}

static string Json<T>(T value) => JsonSerializer.Serialize(value, new JsonSerializerOptions
{
    WriteIndented = true,
    PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
    Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    Converters = { new JsonStringEnumConverter() },
});

int PlanInstall(string directory, string archive, string manifest, bool fullBackup, bool json)
{
    using var transport = new GitHubTransport(); // unused: local files need no network
    var prepared = new PackageService(transport).PrepareLocal(archive, manifest, new ConsoleProgress(), cancel.Token);
    if (prepared.Value is not { } package) return Fail(prepared.Failure!);
    InstallationPlan plan;
    try
    {
        plan = InstallationPlanner.Plan(directory, package, new() { FullBackup = fullBackup }, cancel.Token);
    }
    finally
    {
        if (package.Delete() is { } problem) Console.Error.WriteLine($"Cleanup failed: {Safe(problem)}");
    }
    if (json) Console.WriteLine(Json(plan));
    else PrintPlan(plan);
    if (plan.Operation != PlanOperation.Blocked) return package.CleanupError is null ? 0 : 1;
    return plan.Diagnostics.Any(d => d.Code is DiagnosticCode.PathNotFound or DiagnosticCode.PathNotDirectory
        or DiagnosticCode.InvalidPath) ? 2 : 1;
}

static void PrintPlan(InstallationPlan plan)
{
    const int shown = 10;
    static void Line(string label, object? value, int indent = 0) =>
        Console.WriteLine($"{new string(' ', indent)}{(label + ":").PadRight(34 - indent)}{Safe(value?.ToString())}");

    bool blocked = plan.Operation == PlanOperation.Blocked;
    var summary = plan.Summary;
    var policy = plan.Preservation;
    Console.WriteLine("Installation plan. NOTHING HAS BEEN INSTALLED, MOVED, COPIED OR DELETED.");
    Line("Plan", $"{plan.PlanId}, {plan.CreatedAt:yyyy-MM-dd HH:mm:ss} UTC, Manager {plan.ManagerVersion}");
    Line("Status", blocked ? "Blocked" : "Planned, awaiting confirmation and execution checks");
    Line("Eligibility", plan.Eligibility switch
    {
        PlanEligibility.Production => "production (official stable package)",
        PlanEligibility.DevelopmentOnly => "DEVELOPMENT ONLY (local package files), not for execution",
        _ => "not eligible",
    });
    Line("Operation", plan.Operation);
    Line("Selected path", plan.SelectedPath);
    if (plan.WebUiRoot is not null) Line("WebUI root", plan.WebUiRoot);
    if (plan.WrapperRoot is not null) Line("Wrapper root", plan.WrapperRoot);
    Line("Installed", plan.Existing is not { } found ? "no identified Deforum installation"
        : $"{found.Identity}, version {found.Version ?? "unknown"}{(found.Disabled == true ? ", disabled" : "")}");
    Line("Target", $"Neo Classic {plan.Package.Version} ({plan.Package.Channel}), commit {plan.Package.SourceCommit}");
    Line("Package manifest sha256", plan.Package.ManifestSha256);

    if (plan.Items.Count > 0 && policy.CompletePreservationMandatory)
    {
        Line("Previous installation files", summary.SnapshotFiles);
        Line("New release files", plan.Package.Files);
    }
    else if (plan.Items.Count > 0)
    {
        Console.WriteLine();
        Line("Managed files to replace", summary.ManagedToReplace);
        Line("Missing files to restore", summary.ManagedToRestore);
        Line("New files to add", summary.ManagedToAdd);
        Line("Obsolete managed files", summary.ObsoleteManaged);
        Line("Modified files to preserve", summary.ModifiedToPreserve);
        Line("Additional files to preserve", summary.AdditionalToPreserve);
        Line("Additional folders to preserve", summary.DirectoriesToPreserve);
        Line("Cache files not preserved", summary.CachesOmitted);
        if (summary.DefaultSettingsPreserved)
            Line("Default settings", "modified copy preserved; the new release's defaults are installed");
        foreach (var item in plan.Items.Where(i => i.Disposition == ItemDisposition.PreserveSeparately).Take(shown))
            Console.WriteLine($"      {Safe(item.Path)}  [{item.Class}]");
        int more = plan.Items.Count(i => i.Disposition == ItemDisposition.PreserveSeparately) - shown;
        if (more > 0) Console.WriteLine($"      and {more} more (see --json)");
    }
    else if (plan.Operation == PlanOperation.Install)
    {
        Line("New release files", plan.Package.Files);
    }

    if (!blocked || plan.Items.Count > 0)
    {
        Console.WriteLine();
        Line("Permanent copy", policy.Copy switch
        {
            PermanentCopy.FullSnapshot => $"full snapshot, {policy.PermanentBytes} bytes",
            PermanentCopy.SelectiveFiles => $"modified and additional files only, {policy.PermanentBytes} bytes",
            _ => "none (there is no previous installation)",
        });
        if (policy.TemporaryRollbackRequired)
            Line("Full backup requested", policy.FullBackupRequested ? "yes" : "no");
        Line("Temporary rollback protection", policy.TemporaryRollbackRequired ? "required" : "not needed");
        Line("Mandatory preservation", !policy.MandatoryPreservationRequired ? "nothing to preserve"
            : policy.CompletePreservationMandatory ? $"required: the whole installation ({policy.Reason})"
            : "required: modified and additional files");
        if (policy.TemporaryRollbackRequired)
            Line("Full restore later", policy.FullRestoreAvailable ? "possible" : "not possible: no full snapshot");
    }

    if (plan.Paths is { } paths)
    {
        Console.WriteLine();
        Console.WriteLine("Planned paths (none of them was created):");
        if (paths.ExistingExtension is not null) Line("Existing extension", paths.ExistingExtension, 2);
        Line("Installation target", paths.CanonicalTarget, 2);
        Line("Manager data", paths.DataRoot, 2);
        Line("Staging", paths.Staging, 2);
        if (paths.FullBackup is not null) Line("Full backup", paths.FullBackup, 2);
        if (paths.SelectivePreservation is not null) Line("Preserved files", paths.SelectivePreservation, 2);
        if (paths.Recovery is not null) Line("Recovery", paths.Recovery, 2);
        Line("Logs", paths.Logs, 2);
    }

    var storage = plan.Storage;
    if (storage.Status != StorageStatus.NotEstimated)
    {
        Console.WriteLine();
        Line("Storage estimate", storage.Status);
        Line("Existing installation bytes", storage.ExistingBytes, 2);
        Line("New release bytes", storage.NewReleaseBytes, 2);
        Line("Selective copy bytes", storage.SelectiveBytes, 2);
        Line("Full copy bytes", storage.FullBytes, 2);
        Line("Overhead and margin bytes", storage.OverheadBytes + storage.SafetyMarginBytes, 2);
        Line("Additional space required", storage.RequiredAdditionalBytes, 2);
        Line("Free space", storage.AvailableBytes?.ToString() ?? "unknown", 2);
    }

    if (plan.Diagnostics.Count > 0)
    {
        Console.WriteLine();
        Console.WriteLine("Warnings and blockers:");
        PrintDiagnostics(plan.Diagnostics);
    }
    Console.WriteLine();
    Console.WriteLine("Required before any execution (none of these has been established):");
    foreach (var check in plan.RequiredChecks) Console.WriteLine($"  - {DescribeCheck(check)}");
}

static string DescribeCheck(ExecutionCheck check) => check switch
{
    ExecutionCheck.UserConfirmation => "the user confirms this operation",
    ExecutionCheck.ProductionPackage => "an official stable package replaces this one",
    ExecutionCheck.ForgeStopped => "Forge is verified to be stopped (not checked by this plan)",
    ExecutionCheck.ExclusiveLock => "an exclusive transaction lock is held",
    ExecutionCheck.ReinspectInstallation => "the Forge folder is inspected again",
    ExecutionCheck.ReverifyInventory => "the existing files are inventoried and compared again",
    ExecutionCheck.ReverifyPackage => "the package is verified again",
    ExecutionCheck.RecheckPathsAndVolume => "paths, links and volume are checked again",
    ExecutionCheck.RecheckFreeSpace => "free space is checked again",
    _ => check.ToString(),
};

static void PrintDiagnostics(IReadOnlyList<Diagnostic> diagnostics)
{
    foreach (var d in diagnostics.OrderByDescending(d => d.Severity))
    {
        Console.WriteLine($"  [{d.Severity}] {d.Code}: {Describe(d.Code)}");
        if (d.Path is not null) Console.WriteLine($"      {Safe(d.Path)}");
        if (d.Detail is not null) Console.WriteLine($"      {Safe(d.Detail)}");
    }
}

int Inspect(string directory, bool json)
{
    var report = InstallationInspector.Inspect(directory, token: cancel.Token);
    if (json)
    {
        Console.WriteLine(Json(report));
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
    PrintDiagnostics(report.Diagnostics);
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
    DiagnosticCode.DiscoveryIncomplete => "discovery was not clear enough to plan an installation",
    DiagnosticCode.PathAlias => "the selected path is another name for this folder, which is used instead",
    DiagnosticCode.ExtensionDisabled => "the installed extension is disabled in the WebUI settings",
    DiagnosticCode.PackageUnavailable => "the prepared package is not there any more",
    DiagnosticCode.PackageChanged => "the prepared package changed after it was verified",
    DiagnosticCode.PackageNotStable => "an official package must be of the stable channel",
    DiagnosticCode.ManagerTooOld => "this Manager is too old for the package",
    DiagnosticCode.DevelopmentOnlyPackage => "local package files: the plan is for development only",
    DiagnosticCode.DowngradeBlocked => "the installed version is newer; there is no automatic downgrade",
    DiagnosticCode.VersionUncertain => "the installed version cannot be told; planned as a replacement",
    DiagnosticCode.CompletePreservationRequired => "no usable previous manifest: everything is preserved",
    DiagnosticCode.InstallationModified => "managed files differ from the previous release",
    DiagnosticCode.SettingsPreserved => "modified default settings are preserved, not applied to the new release",
    DiagnosticCode.InstallationChanged => "the installation changed while it was being read",
    DiagnosticCode.NameCollision => "two names differ only in letter case",
    DiagnosticCode.DataRootUnsafe => "the Manager data folder cannot be used safely",
    DiagnosticCode.DataRootOccupied => "the Manager data folder holds something that is not known to be the Manager's",
    DiagnosticCode.RecoveryStatePresent => "something of an unfinished operation is there; it is not touched",
    DiagnosticCode.PathOverlap => "folders that must be separate overlap",
    DiagnosticCode.FileSystemUncertain => "Windows could not describe the file system",
    DiagnosticCode.UnsupportedFileSystem => "only local NTFS or ReFS drives are supported",
    DiagnosticCode.DifferentVolume => "the folders involved are on different volumes",
    DiagnosticCode.InsufficientSpace => "not enough free space",
    DiagnosticCode.FreeSpaceUnknown => "free space cannot be determined",
    DiagnosticCode.StorageEstimateUnreliable => "the space needed cannot be estimated",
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
