namespace NeoClassicManager.Core;

/// <summary>Stable identifiers of why an operation failed; user-facing text belongs to the presentation layer.</summary>
public enum FailureKind
{
    NetworkUnavailable,
    Timeout,
    RateLimited,
    Cancelled,
    UnsafeRedirect,
    HttpError,
    ResponseTooLarge,
    InvalidResponse,
    InvalidCatalog,
    UnsupportedCatalogSchema,
    NoStableRelease,
    ReleaseNotFound,
    InvalidRelease,
    SourceCommitMismatch,
    InvalidManifest,
    ManagerTooOld,
    IntegrityMismatch,
    InvalidArchive,
    FileSystem,
}

/// <param name="Detail">Technical English for logs. Never holds a URL query string.</param>
/// <param name="RetryAfter">When a rate limit ends, if GitHub said so.</param>
/// <param name="CleanupError">Set when temporary files of the failed operation could not all be removed.</param>
public sealed record Failure(
    FailureKind Kind, string Detail, DateTimeOffset? RetryAfter = null, string? CleanupError = null);

/// <summary>Exactly one of <see cref="Value"/> and <see cref="Failure"/> is set.</summary>
public sealed record Result<T>(T? Value, Failure? Failure) where T : class
{
    public bool Succeeded => Failure is null;

    internal static Result<T> Ok(T value) => new(value, null);
    internal static Result<T> Failed(Failure failure) => new(null, failure);
}

public enum OperationStage
{
    CheckingCatalog,
    CheckingRelease,
    DownloadingManifest,
    ValidatingManifest,
    DownloadingPackage,
    VerifyingArchive,
    PreparingFiles,
    Completed,
}

/// <summary>Totals are present only where they are known in advance.</summary>
public sealed record OperationProgress(
    OperationStage Stage,
    long? BytesDone = null,
    long? BytesTotal = null,
    int? FilesDone = null,
    int? FilesTotal = null);

/// <summary>Carries a <see cref="Failure"/> inside the core; public entry points return it as a result.</summary>
internal sealed class OperationFailedException(FailureKind kind, string detail, DateTimeOffset? retryAfter = null)
    : Exception(detail)
{
    public Failure Failure { get; } = new(kind, detail, retryAfter);

    /// <summary>The HTTP status, when the server answered with one.</summary>
    public int? Status { get; init; }
}
