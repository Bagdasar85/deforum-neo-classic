namespace NeoClassicManager.Core;

/// <summary>Blocking: modifications must not be planned until the condition is resolved.</summary>
public enum DiagnosticSeverity { Info, Warning, Blocking }

/// <summary>Stable identifiers; user-facing text is chosen by the presentation layer.</summary>
public enum DiagnosticCode
{
    InvalidPath,
    PathNotFound,
    PathNotDirectory,
    PathAccessDenied,
    PathUnreadable,
    RedirectedPath,
    NetworkPath,
    Cancelled,

    ForgeNotRecognized,
    ForgePartialStructure,
    GenericWebUi,
    AmbiguousForgeLayout,
    ExtensionsDirectoryMissing,
    ExtensionsPathNotDirectory,

    EnumerationLimitReached,
    ExtensionUnreadable,
    ExtensionRedirected,
    PartialDeforumMatch,
    MultipleDeforumCandidates,
    CanonicalTargetUnrelated,
    CanonicalTargetUncertain,

    ContentTooLarge,
    InvalidVersionFile,
    InvalidDeployMetadata,
    InvalidReleaseManifest,
    InvalidGitConfig,
    GitPointerNotFollowed,
    InvalidWebUiConfig,
    ProvenanceConflict,
    VersionMismatch,
    InventoryIncomplete,

    // Installation planning.
    DiscoveryIncomplete,
    PathAlias,
    ExtensionDisabled,
    PackageUnavailable,
    PackageChanged,
    PackageNotStable,
    ManagerTooOld,
    DevelopmentOnlyPackage,
    DowngradeBlocked,
    VersionUncertain,
    CompletePreservationRequired,
    InstallationModified,
    SettingsPreserved,
    InstallationChanged,
    NameCollision,
    DataRootUnsafe,
    DataRootOccupied,
    RecoveryStatePresent,
    PathOverlap,
    FileSystemUncertain,
    UnsupportedFileSystem,
    DifferentVolume,
    InsufficientSpace,
    FreeSpaceUnknown,
    StorageEstimateUnreliable,
}

/// <param name="Detail">Technical detail for logs; not intended for localization.</param>
public sealed record Diagnostic(
    DiagnosticCode Code, DiagnosticSeverity Severity, string? Path = null, string? Detail = null);
