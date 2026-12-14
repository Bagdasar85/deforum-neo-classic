using System.Security.Cryptography;
using System.Text;

namespace NeoClassicManager.Core;

public sealed record PlanOptions
{
    /// <summary>Keep a permanent copy of the whole previous installation. On by default.</summary>
    public bool FullBackup { get; init; } = true;

    public InventoryLimits Inventory { get; init; } = new();
}

/// <summary>What the planner asks of its surroundings; replaced in tests.</summary>
internal sealed record PlanEnvironment(string ManagerVersion, Func<string, FileSystemFacts?> Facts)
{
    public static PlanEnvironment Default { get; } = new(ManagerInfo.Version, FileSystemFacts.Query);
}

/// <summary>
/// Combines discovery and a prepared package into a plan. It reads the selected Forge folder and the package and
/// writes nothing anywhere. The result is advice: see <see cref="InstallationPlan.RequiredChecks"/>.
/// </summary>
public static class InstallationPlanner
{
    public const string DataDirectoryName = "NeoClassicManager";

    private const string Backups = "backups";
    private const string Preserved = "preserved-user-files";
    private const string Staging = "staging";
    private const string Recovery = "recovery";
    private const string Logs = "logs";
    private static readonly string[] DataDirectories = [Backups, Preserved, Staging, Recovery, Logs];
    private static readonly string[] SupportedFileSystems = ["NTFS", "ReFS"];

    public static InstallationPlan Plan(
        string selectedPath, PreparedPackage package, PlanOptions? options = null, CancellationToken token = default) =>
        Plan(selectedPath, package, options ?? new(), PlanEnvironment.Default, token);

    internal static InstallationPlan Plan(
        string selectedPath, PreparedPackage package, PlanOptions options, PlanEnvironment environment,
        CancellationToken token)
    {
        var draft = new Draft(selectedPath, package, options, environment);
        try
        {
            draft.Build(token);
        }
        catch (OperationCanceledException)
        {
            draft.Items.Clear();
            draft.InventoryDigest = null;
            draft.Preservation = PreservationPlan.Nothing(options.FullBackup);
            draft.Storage = StorageEstimate.None;
            draft.Paths = null;
            draft.Block(DiagnosticCode.Cancelled, selectedPath);
        }
        return draft.Finish();
    }

    /// <summary>
    /// The same root for the wrapper and for its "webui" folder: the wrapper is claimed only when its launcher
    /// files are there, however the folder was selected.
    /// </summary>
    internal static string WrapperOrWebUi(string webUiRoot) => ForgeDiscovery.FindWrapper(webUiRoot) ?? webUiRoot;

    private sealed class Draft(
        string selectedPath, PreparedPackage package, PlanOptions options, PlanEnvironment environment)
    {
        private readonly List<Diagnostic> _diagnostics = [];
        private readonly string _id = Guid.NewGuid().ToString("N");
        private readonly DateTimeOffset _created = DateTimeOffset.UtcNow;

        private PlanOperation _operation = PlanOperation.Blocked;
        private PlanEligibility _eligibility = PlanEligibility.NotEligible;
        private ForgeInfo? _forge;
        private string? _wrapper;
        private ExistingInstallation? _existing;

        public List<PlannedItem> Items { get; } = [];
        public string? InventoryDigest { get; set; }
        public PreservationPlan Preservation { get; set; } = PreservationPlan.Nothing(options.FullBackup);
        public StorageEstimate Storage { get; set; } = StorageEstimate.None;
        public PlanPaths? Paths { get; set; }

        private bool Blocked => _diagnostics.Any(d => d.Severity == DiagnosticSeverity.Blocking);

        public void Block(DiagnosticCode code, string? path = null, string? detail = null) =>
            _diagnostics.Add(new(code, DiagnosticSeverity.Blocking, path, detail));

        private void Warn(DiagnosticCode code, string? path = null, string? detail = null) =>
            _diagnostics.Add(new(code, DiagnosticSeverity.Warning, path, detail));

        private void Note(DiagnosticCode code, string? path = null, string? detail = null) =>
            _diagnostics.Add(new(code, DiagnosticSeverity.Info, path, detail));

        public InstallationPlan Finish()
        {
            var manifest = package.Manifest;
            var operation = Blocked ? PlanOperation.Blocked : _operation;
            List<ExecutionCheck> checks =
            [
                ExecutionCheck.UserConfirmation, ExecutionCheck.ForgeStopped, ExecutionCheck.ExclusiveLock,
                ExecutionCheck.ReinspectInstallation, ExecutionCheck.ReverifyPackage,
                ExecutionCheck.RecheckPathsAndVolume, ExecutionCheck.RecheckFreeSpace,
            ];
            if (_existing is not null) checks.Add(ExecutionCheck.ReverifyInventory);
            if (_eligibility != PlanEligibility.Production) checks.Add(ExecutionCheck.ProductionPackage);

            return new()
            {
                PlanId = _id,
                CreatedAt = _created,
                ManagerVersion = environment.ManagerVersion,
                Operation = operation,
                Eligibility = _eligibility,
                SelectedPath = selectedPath,
                WebUiRoot = _forge?.WebUiRoot,
                WrapperRoot = _wrapper,
                Existing = _existing,
                Package = new(manifest.Version, manifest.Channel, manifest.SourceCommit, manifest.ReleaseTag,
                    manifest.MinimumManagerVersion, package.ManifestSha256, package.Origin, manifest.Files.Count,
                    manifest.Files.Sum(f => f.SizeBytes)),
                Items = Items.AsReadOnly(),
                InventoryDigest = InventoryDigest,
                Preservation = Preservation,
                Paths = Paths,
                Storage = Storage,
                Diagnostics = _diagnostics.Distinct().ToList().AsReadOnly(),
                RequiredChecks = checks.AsReadOnly(),
            };
        }

        public void Build(CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            CheckPackage(token);
            var report = Discover(token);
            if (Blocked || report is null || _forge?.WebUiRoot is not { } webUi) return;

            var candidate = report.Candidates.Count == 1 ? report.Candidates[0] : null;
            if (candidate is not null)
            {
                _existing = new(candidate.Path, candidate.DirectoryName, candidate.Identity, candidate.Version,
                    candidate.Disabled, null);
                if (candidate.Disabled == true) Note(DiagnosticCode.ExtensionDisabled, candidate.Path);
            }
            _operation = candidate is null ? PlanOperation.Install : SelectOperation(candidate, report);
            if (Blocked) return;

            var extensions = _forge.ExtensionsDirectory!;
            var target = Path.Combine(extensions, ReleaseManifest.InstallDirectory);
            _wrapper = ForgeDiscovery.FindWrapper(webUi);
            var anchor = WrapperOrWebUi(webUi);
            var data = Path.Combine(anchor, DataDirectoryName);

            var facts = CheckFileSystem(anchor, extensions, candidate?.Path);
            CheckDataRoot(data);
            CheckRelationships(extensions, candidate?.Path, target, data);

            var inventory = new Inventory([], true, false);
            ReleaseManifest? previous = null;
            var reason = MandatoryReason.None;
            if (candidate is not null)
            {
                inventory = InstallationInventory.Take(candidate.Path, options.Inventory, token);
                ReportProblems(candidate.Path, inventory);
                if (inventory.Complete) InventoryDigest = InstallationInventory.Digest(inventory);
                (previous, reason) = Baseline(candidate, report);
                Items.AddRange(PreservationPlanner.Classify(inventory, previous, package.Manifest));
                Preservation = PreservationPlanner.Policy(Items, inventory, reason, options.FullBackup);
                ReportPreservation(candidate.Path);
            }
            token.ThrowIfCancellationRequested();

            Storage = StorageEstimator.Estimate(
                package.Manifest.Files, new FileInfo(package.ManifestPath).Length, inventory.Entries,
                Items.Where(i => i.Disposition == ItemDisposition.PreserveSeparately).ToList(),
                Preservation.Copy, facts?.ClusterBytes ?? 64 * 1024, facts?.AvailableBytes);
            if (!inventory.Complete) Storage = Storage with { Status = StorageStatus.Unreliable };
            switch (Storage.Status)
            {
                case StorageStatus.Insufficient:
                    Block(DiagnosticCode.InsufficientSpace, anchor,
                        $"{Storage.RequiredAdditionalBytes} bytes needed, {Storage.AvailableBytes} available");
                    break;
                case StorageStatus.FreeSpaceUnknown:
                    Block(DiagnosticCode.FreeSpaceUnknown, anchor);
                    break;
                case StorageStatus.Unreliable when inventory.Complete:
                    Block(DiagnosticCode.StorageEstimateUnreliable, anchor);
                    break;
            }

            var stamp = $"{_created:yyyyMMdd-HHmmss}-{_id[..8]}";
            Paths = new(
                candidate?.Path,
                candidate?.DirectoryName,
                target,
                package.ContentDirectory,
                data,
                Path.Combine(data, Staging, _id),
                Preservation.Copy == PermanentCopy.FullSnapshot ? Path.Combine(data, Backups, stamp) : null,
                Preservation.Copy == PermanentCopy.SelectiveFiles && Preservation.MandatoryPreservationRequired
                    ? Path.Combine(data, Preserved, stamp) : null,
                candidate is null ? null : Path.Combine(data, Recovery, _id),
                Path.Combine(data, Logs));
        }

        /// <summary>The package may have been changed or removed since it was prepared.</summary>
        private void CheckPackage(CancellationToken token)
        {
            var manifest = package.Manifest;
            if (!package.IsOwned)
            {
                Block(DiagnosticCode.PackageUnavailable, detail: "the prepared package has been released");
                return;
            }
            if (ProductVersion.Parse(environment.ManagerVersion) < ProductVersion.Parse(manifest.MinimumManagerVersion))
                Block(DiagnosticCode.ManagerTooOld, detail: $"engine {manifest.Version} requires Manager "
                    + $"{manifest.MinimumManagerVersion} or newer; this is {environment.ManagerVersion}");
            if (package.Origin == PackageOrigin.OfficialStableRelease && manifest.Channel != "stable")
                Block(DiagnosticCode.PackageNotStable, detail: manifest.Channel);

            if (SafeFileSystem.ProbeFromRoot(package.ContentDirectory, out var offending) != EntryKind.Directory)
            {
                Block(DiagnosticCode.PackageUnavailable, offending);
                return;
            }
            var status = SafeFileSystem.ReadBounded(package.WorkDirectory,
                Path.GetFileName(package.ManifestPath), ReleaseManifest.MaxManifestSize, out var data);
            if (status != ReadStatus.Ok || Convert.ToHexStringLower(SHA256.HashData(data)) != package.ManifestSha256)
            {
                Block(DiagnosticCode.PackageChanged, package.ManifestPath, "the manifest is missing or changed");
                return;
            }

            var content = InstallationInventory.Take(package.ContentDirectory,
                new() { MaxEntries = ReleaseManifest.MaxEntries * 8 }, token);
            var files = content.Entries.Where(e => e.Kind == ItemKind.File)
                .ToDictionary(e => e.Path, StringComparer.Ordinal);
            var directories = PreservationPlanner.Directories(manifest.Files.Select(f => f.Path));
            var problems = manifest.Files
                .Where(f => !files.TryGetValue(f.Path, out var found) || found.Size != f.SizeBytes
                    || found.Sha256 != f.Sha256)
                .Select(f => f.Path)
                .Concat(files.Keys.Except(manifest.Files.Select(f => f.Path), StringComparer.Ordinal))
                .Concat(content.Entries.Where(e => e.Problem != InventoryProblem.None
                    || e.Kind == ItemKind.Directory && !directories.Contains(e.Path)).Select(e => e.Path))
                .ToList();
            if (!content.Complete || problems.Count > 0)
            {
                Block(DiagnosticCode.PackageChanged, package.ContentDirectory,
                    string.Join(", ", problems.Distinct().Take(3)));
                return;
            }

            if (Blocked) return;
            if (package.Origin == PackageOrigin.OfficialStableRelease) _eligibility = PlanEligibility.Production;
            else
            {
                _eligibility = PlanEligibility.DevelopmentOnly;
                Warn(DiagnosticCode.DevelopmentOnlyPackage);
            }
        }

        private InspectionReport? Discover(CancellationToken token)
        {
            var path = selectedPath;
            var normalized = InstallationInspector.Normalize(selectedPath);
            // Short names and substituted drives would give one installation two names and two data roots.
            if (normalized is not null
                && SafeFileSystem.ProbeFromRoot(normalized, out _) == EntryKind.Directory
                && environment.Facts(normalized) is { } facts)
            {
                path = facts.FinalPath;
                if (!SafeFileSystem.SamePath(facts.FinalPath, normalized))
                    Note(DiagnosticCode.PathAlias, facts.FinalPath);
            }

            var report = InstallationInspector.Inspect(path, new()
            {
                MaxInventoryEntries = options.Inventory.MaxEntries,
                MaxDepth = options.Inventory.MaxDepth,
            }, token);
            token.ThrowIfCancellationRequested();
            _forge = report.Forge;

            // Discovery only warns about a missing extensions folder; installing into it is another matter.
            _diagnostics.AddRange(report.Diagnostics.Select(d => d.Code == DiagnosticCode.ExtensionsDirectoryMissing
                ? d with { Severity = DiagnosticSeverity.Blocking } : d));
            if (!Blocked && (report.Outcome != InspectionOutcome.Completed
                || report.Forge is not { Structure: ForgeStructure.Recognized }
                || report.Deforum is not (DeforumState.NotDetected or DeforumState.Single)
                || !report.ReadyForPlanning))
                Block(DiagnosticCode.DiscoveryIncomplete, path);
            return report;
        }

        private PlanOperation SelectOperation(DeforumCandidate candidate, InspectionReport report)
        {
            switch (candidate.Identity)
            {
                case DeforumIdentity.NeoClassicRelease or DeforumIdentity.NeoClassicDevelopment
                    or DeforumIdentity.NeoClassicSource:
                    break;
                case DeforumIdentity.ConflictingProvenance:
                    Block(DiagnosticCode.ProvenanceConflict, candidate.Path);
                    return PlanOperation.Blocked;
                case DeforumIdentity.NeoClassicProbable:
                    // Too little to call it Neo Classic, so its version number is not compared.
                    Warn(DiagnosticCode.VersionUncertain, candidate.Path,
                        $"probably Neo Classic{(candidate.Version is null ? "" : $", VERSION {candidate.Version}")}");
                    return PlanOperation.Replace;
                default:
                    return PlanOperation.Replace;
            }

            var target = ProductVersion.Parse(package.Manifest.Version);
            var known = new List<ProductVersion>();
            foreach (var text in new[] { candidate.Version, VersionFile(candidate.Path) })
                if (ProductVersion.TryParse(text, out var version)) known.Add(version);
            if (known.Count > 0 && known.Max() > target)
            {
                Block(DiagnosticCode.DowngradeBlocked, candidate.Path,
                    $"installed {known.Max()} is newer than {target}");
                return PlanOperation.Blocked;
            }
            if (known.Count == 0 || Contradictory(report))
            {
                Warn(DiagnosticCode.VersionUncertain, candidate.Path);
                return PlanOperation.Replace;
            }
            return known[0] < target ? PlanOperation.Update : PlanOperation.Reinstall;
        }

        private static bool Contradictory(InspectionReport report) =>
            report.Diagnostics.Any(d => d.Code == DiagnosticCode.VersionMismatch);

        private static string? VersionFile(string directory) =>
            SafeFileSystem.ReadBounded(directory, "VERSION", 64 * 1024, out var data) == ReadStatus.Ok
                ? Encoding.UTF8.GetString(data).TrimStart('﻿').Trim() : null;

        /// <summary>The previous manifest, if it can serve as a baseline; otherwise why it cannot.</summary>
        private (ReleaseManifest?, MandatoryReason) Baseline(DeforumCandidate candidate, InspectionReport report)
        {
            var status = SafeFileSystem.ReadBounded(
                candidate.Path, ".deforum-release.json", ReleaseManifest.MaxManifestSize, out var data);
            if (status == ReadStatus.Missing && candidate.Release is null)
                return (null, MandatoryReason.NoPreviousManifest);
            if (status != ReadStatus.Ok || !ReleaseManifest.TryParse(data, out var manifest, out _))
            {
                if (candidate.Release is not null) Block(DiagnosticCode.InstallationChanged, candidate.Path);
                return (null, MandatoryReason.InvalidPreviousManifest);
            }
            if (candidate.Release is not { } seen || candidate.Identity != DeforumIdentity.NeoClassicRelease
                || seen.Version != manifest!.Version || seen.SourceCommit != manifest.SourceCommit)
            {
                Block(DiagnosticCode.InstallationChanged, candidate.Path);
                return (null, MandatoryReason.InvalidPreviousManifest);
            }
            return Contradictory(report)
                ? (null, MandatoryReason.ContradictoryMetadata) : (manifest, MandatoryReason.None);
        }

        private void ReportProblems(string root, Inventory inventory)
        {
            if (inventory.LimitReached) Block(DiagnosticCode.InventoryIncomplete, root, "a limit was reached");
            foreach (var entry in inventory.Entries.Where(e => e.Problem != InventoryProblem.None).Take(20))
                Block(entry.Problem switch
                {
                    InventoryProblem.Redirected or InventoryProblem.AmbiguousName => DiagnosticCode.ExtensionRedirected,
                    InventoryProblem.NameCollision => DiagnosticCode.NameCollision,
                    InventoryProblem.Changed => DiagnosticCode.InstallationChanged,
                    _ => DiagnosticCode.ExtensionUnreadable,
                }, Path.Combine(root, entry.Path.Replace('/', '\\')));
            if (!inventory.Complete && !Blocked) Block(DiagnosticCode.InventoryIncomplete, root);
        }

        private void ReportPreservation(string path)
        {
            if (Preservation.CompletePreservationMandatory)
                Warn(DiagnosticCode.CompletePreservationRequired, path, Preservation.Reason.ToString());
            int modified = Items.Count(i => i.Class == ItemClass.ManagedModified);
            int missing = Items.Count(i => i.Class == ItemClass.ManagedMissing);
            if (modified + missing > 0)
                Warn(DiagnosticCode.InstallationModified, path, $"{modified} modified, {missing} missing");
            if (Items.Any(i => i.Class == ItemClass.ManagedModified && string.Equals(
                    i.Path, PreservationPlanner.DefaultSettings, StringComparison.OrdinalIgnoreCase)))
                Note(DiagnosticCode.SettingsPreserved, path);
        }

        /// <returns>The facts of the volume that would receive the writes.</returns>
        private FileSystemFacts? CheckFileSystem(string anchor, string extensions, string? existing)
        {
            FileSystemFacts? Examine(string directory)
            {
                if (SafeFileSystem.ProbeFromRoot(directory, out var offending) != EntryKind.Directory)
                {
                    Block(DiagnosticCode.RedirectedPath, offending);
                    return null;
                }
                var facts = environment.Facts(directory);
                if (facts is null) Block(DiagnosticCode.FileSystemUncertain, directory);
                else if (facts.DriveType == DriveType.Network) Block(DiagnosticCode.NetworkPath, directory);
                else if (facts.DriveType is not (DriveType.Fixed or DriveType.Removable)
                    || !SupportedFileSystems.Contains(facts.FileSystem, StringComparer.OrdinalIgnoreCase))
                    Block(DiagnosticCode.UnsupportedFileSystem, directory, $"{facts.FileSystem}, {facts.DriveType}");
                return facts;
            }

            var root = Examine(anchor);
            var others = new List<FileSystemFacts?> { Examine(extensions) };
            if (existing is not null)
            {
                var facts = Examine(existing);
                others.Add(facts);
                _existing = _existing! with { FileSystemId = facts?.FileId };
            }
            if (root is not null && others.Any(o => o is not null && o.VolumeSerial != root.VolumeSerial))
                Block(DiagnosticCode.DifferentVolume, extensions,
                    "the extensions folder and the Manager folder must be on one volume");
            return root;
        }

        /// <summary>A folder with the right name is not thereby the Manager's: only an empty skeleton passes.</summary>
        private void CheckDataRoot(string data)
        {
            var kind = SafeFileSystem.ProbeFromRoot(data, out var offending);
            if (kind == EntryKind.Missing) return;
            if (kind != EntryKind.Directory)
            {
                Block(DiagnosticCode.DataRootUnsafe, offending);
                return;
            }
            var entries = new List<FileSystemInfo>();
            if (!SafeFileSystem.TryList(data, 100, CancellationToken.None, entries))
            {
                Block(DiagnosticCode.DataRootUnsafe, data, "cannot be listed completely");
                return;
            }
            foreach (var entry in entries)
            {
                if ((entry.Attributes & FileAttributes.ReparsePoint) != 0)
                    Block(DiagnosticCode.DataRootUnsafe, entry.FullName);
                else if ((entry.Attributes & FileAttributes.Directory) == 0
                    || !DataDirectories.Contains(entry.Name, StringComparer.OrdinalIgnoreCase))
                    Block(DiagnosticCode.DataRootOccupied, entry.FullName);
                else
                {
                    var content = new List<FileSystemInfo>();
                    if (SafeFileSystem.TryList(entry.FullName, 1, CancellationToken.None, content)
                        && content.Count == 0) continue;
                    bool unfinished = entry.Name.Equals(Staging, StringComparison.OrdinalIgnoreCase)
                        || entry.Name.Equals(Recovery, StringComparison.OrdinalIgnoreCase);
                    Block(unfinished ? DiagnosticCode.RecoveryStatePresent : DiagnosticCode.DataRootOccupied,
                        entry.FullName);
                }
            }
        }

        private void CheckRelationships(string extensions, string? existing, string target, string data)
        {
            static bool Inside(string child, string parent) =>
                (child + "\\").StartsWith(parent + "\\", StringComparison.OrdinalIgnoreCase);

            if (Inside(data, extensions) || Inside(extensions, data))
                Block(DiagnosticCode.PathOverlap, data);
            if (existing is not null && !SafeFileSystem.SamePath(existing, target)
                && (Inside(existing, target) || Inside(target, existing)))
                Block(DiagnosticCode.PathOverlap, target);
            var work = package.WorkDirectory;
            if (Inside(work, extensions) || Inside(work, data) || Inside(data, work) || Inside(extensions, work))
                Block(DiagnosticCode.PathOverlap, work);
        }
    }
}
