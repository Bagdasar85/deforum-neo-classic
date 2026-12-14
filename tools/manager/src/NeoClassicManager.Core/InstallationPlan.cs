namespace NeoClassicManager.Core;

public enum PlanOperation
{
    /// <summary>The operation cannot be planned safely; the blocking diagnostics say why.</summary>
    Blocked,
    Install,
    /// <summary>Another Deforum, or a Neo Classic whose version cannot be told.</summary>
    Replace,
    Update,
    Reinstall,
}

public enum PlanEligibility
{
    /// <summary>The package is unusable, so the plan is good for nothing.</summary>
    NotEligible,
    /// <summary>Local package files. Never to be executed against a real installation.</summary>
    DevelopmentOnly,
    /// <summary>An official stable package. The execution checks are still required.</summary>
    Production,
}

public enum ItemKind { File, Directory, Other }

public enum ItemClass
{
    ManagedUnchanged,
    ManagedModified,
    ManagedMissing,
    /// <summary>Unchanged, and the new release no longer ships it.</summary>
    ManagedObsolete,
    ManagedNew,
    Unmanaged,
    ManagedDirectory,
    UnmanagedDirectory,
    InstallationMetadata,
    PythonCache,
    /// <summary>There is no usable previous manifest to compare with.</summary>
    Unclassified,
    Unsafe,
}

/// <summary>What a later transaction is to do with the object. Nothing here has been done.</summary>
public enum ItemDisposition
{
    NoAction,
    ReplaceWithRelease,
    RetireFromActive,
    PreserveSeparately,
    RestoreFromRelease,
    AddFromRelease,
    ReplaceMetadata,
    /// <summary>Not needed in a selective copy. A full snapshot and temporary rollback still keep it.</summary>
    OmitFromPreservation,
    PreserveInSnapshot,
    Block,
}

/// <param name="Path">'/'-separated, relative to the extension directory.</param>
/// <param name="InNewRelease">The new package has a file at this path.</param>
/// <param name="Sha256">Of the installed file; of the manifest entry for missing and new files.</param>
public sealed record PlannedItem(
    string Path,
    ItemKind Kind,
    ItemClass Class,
    ItemDisposition Disposition,
    bool InNewRelease,
    long? SizeBytes = null,
    string? Sha256 = null,
    FileAttributes? Attributes = null);

public sealed record PackageSummary(
    string Version,
    string Channel,
    string SourceCommit,
    string ReleaseTag,
    string MinimumManagerVersion,
    string ManifestSha256,
    PackageOrigin Origin,
    int Files,
    long ExpandedBytes);

/// <param name="FileSystemId">Volume serial and file id at planning time, or null if Windows gave none.</param>
public sealed record ExistingInstallation(
    string Path,
    string DirectoryName,
    DeforumIdentity Identity,
    string? Version,
    bool? Disabled,
    string? FileSystemId);

public enum PermanentCopy { None, SelectiveFiles, FullSnapshot }

public enum MandatoryReason
{
    None,
    NoPreviousManifest,
    InvalidPreviousManifest,
    /// <summary>The VERSION file and the previous manifest disagree.</summary>
    ContradictoryMetadata,
}

/// <param name="TemporaryRollbackRequired">The old directory must stay recoverable until success.</param>
/// <param name="FullBackupRequested">The user's preference; it cannot lift a mandatory requirement.</param>
/// <param name="SelectiveFiles">Modified and unmanaged files that must survive, however they are stored.</param>
/// <param name="FullRestoreAvailable">A permanent copy of the whole previous installation will exist.</param>
public sealed record PreservationPlan(
    bool TemporaryRollbackRequired,
    bool FullBackupRequested,
    bool CompletePreservationMandatory,
    MandatoryReason Reason,
    PermanentCopy Copy,
    int SelectiveFiles,
    int SelectiveDirectories,
    long SelectiveBytes,
    long PermanentBytes,
    bool FullRestoreAvailable)
{
    /// <summary>Something of the old installation must be kept permanently, whatever the user prefers.</summary>
    public bool MandatoryPreservationRequired =>
        CompletePreservationMandatory || SelectiveFiles > 0 || SelectiveDirectories > 0;

    internal static PreservationPlan Nothing(bool requested) =>
        new(false, requested, false, MandatoryReason.None, PermanentCopy.None, 0, 0, 0, 0, false);
}

/// <summary>
/// Where a later transaction would work. Nothing here was created. A null path is one the operation does not need.
/// </summary>
public sealed record PlanPaths(
    string? ExistingExtension,
    string? OriginalDirectoryName,
    string CanonicalTarget,
    string PackageContent,
    string DataRoot,
    string Staging,
    string? FullBackup,
    string? SelectivePreservation,
    string? Recovery,
    string Logs);

public enum StorageStatus { NotEstimated, Sufficient, Insufficient, FreeSpaceUnknown, Unreliable }

/// <param name="ExistingBytes">Already on disk. Renaming it aside costs nothing more.</param>
/// <param name="OverheadBytes">Cluster rounding, file system records, metadata and journal.</param>
/// <param name="RequiredAdditionalBytes">Free space the proposed transaction would need, margin included.</param>
public sealed record StorageEstimate(
    StorageStatus Status,
    long ExistingBytes,
    long NewReleaseBytes,
    long SelectiveBytes,
    long FullBytes,
    long OverheadBytes,
    long SafetyMarginBytes,
    long RequiredAdditionalBytes,
    long? AvailableBytes)
{
    internal static StorageEstimate None { get; } = new(StorageStatus.NotEstimated, 0, 0, 0, 0, 0, 0, 0, null);
}

/// <summary>What has to be true immediately before anything is changed. None of it is established by a plan.</summary>
public enum ExecutionCheck
{
    UserConfirmation,
    ProductionPackage,
    ForgeStopped,
    ExclusiveLock,
    ReinspectInstallation,
    ReverifyInventory,
    ReverifyPackage,
    RecheckPathsAndVolume,
    RecheckFreeSpace,
}

/// <summary>Counts derived from the items.</summary>
public sealed record PlanSummary(
    int ManagedToReplace,
    int ManagedToRestore,
    int ManagedToAdd,
    int ObsoleteManaged,
    int ModifiedToPreserve,
    int AdditionalToPreserve,
    int DirectoriesToPreserve,
    int CachesOmitted,
    int SnapshotFiles,
    bool DefaultSettingsPreserved);

/// <summary>
/// An advisory snapshot of what an installation would do. It authorizes nothing: whoever executes has to repeat
/// the checks under its own lock. Plans are made only by <see cref="InstallationPlanner"/> and are not read back.
/// </summary>
public sealed class InstallationPlan
{
    internal InstallationPlan() { }

    public required string PlanId { get; init; }
    public required DateTimeOffset CreatedAt { get; init; }
    public required string ManagerVersion { get; init; }
    public required PlanOperation Operation { get; init; }
    public required PlanEligibility Eligibility { get; init; }
    public required string SelectedPath { get; init; }
    public required string? WebUiRoot { get; init; }
    public required string? WrapperRoot { get; init; }
    public required ExistingInstallation? Existing { get; init; }
    public required PackageSummary Package { get; init; }
    public required IReadOnlyList<PlannedItem> Items { get; init; }
    /// <summary>SHA-256 over the existing installation's inventory, or null when none was completed.</summary>
    public required string? InventoryDigest { get; init; }
    public required PreservationPlan Preservation { get; init; }
    public required PlanPaths? Paths { get; init; }
    public required StorageEstimate Storage { get; init; }
    public required IReadOnlyList<Diagnostic> Diagnostics { get; init; }
    public required IReadOnlyList<ExecutionCheck> RequiredChecks { get; init; }

    public PlanSummary Summary
    {
        get
        {
            int Count(Func<PlannedItem, bool> match) => Items.Count(match);
            static bool File(PlannedItem i) => i.Kind == ItemKind.File;
            return new(
                Count(i => i.InNewRelease && i.Class is ItemClass.ManagedUnchanged or ItemClass.ManagedModified),
                Count(i => i.Disposition == ItemDisposition.RestoreFromRelease),
                Count(i => i.Class == ItemClass.ManagedNew),
                Count(i => !i.InNewRelease && i.Class is ItemClass.ManagedObsolete or ItemClass.ManagedModified
                    or ItemClass.ManagedMissing),
                Count(i => i.Class == ItemClass.ManagedModified),
                Count(i => File(i) && i.Class == ItemClass.Unmanaged),
                Count(i => i.Class == ItemClass.UnmanagedDirectory),
                Count(i => File(i) && i.Disposition == ItemDisposition.OmitFromPreservation),
                Count(i => File(i) && i.Disposition == ItemDisposition.PreserveInSnapshot),
                Items.Any(i => i.Class == ItemClass.ManagedModified
                    && string.Equals(i.Path, PreservationPlanner.DefaultSettings, StringComparison.OrdinalIgnoreCase)));
        }
    }
}
