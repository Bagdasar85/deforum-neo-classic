namespace NeoClassicManager.Core;

/// <summary>The installed engine compared with the advertised stable release.</summary>
public enum EngineVersionStatus
{
    NoStableRelease,
    /// <summary>No Forge folder was given.</summary>
    NotCompared,
    NotInstalled,
    /// <summary>Another Deforum, or one whose origin is unknown or contradictory: its version means nothing here.</summary>
    NotNeoClassic,
    LocalVersionUnknown,
    UpToDate,
    UpdateAvailable,
    /// <summary>A development or withdrawn version; no downgrade is recommended.</summary>
    LocalNewerThanStable,
    /// <summary>The numbers are equal, but the advertised release could not be confirmed.</summary>
    RemoteUnverified,
}

public enum ManagerUpdateStatus
{
    NoStableRelease,
    UpToDate,
    UpdateAvailable,
    /// <summary>This Manager is too old for online installation.</summary>
    UpdateRequired,
    LocalNewerThanStable,
    /// <summary>The numbers are equal, but the advertised release could not be confirmed.</summary>
    RemoteUnverified,
}

/// <param name="LocallyModified">Independent of the version: managed files differ from the local manifest.</param>
/// <param name="EligibleForPreparation">The release was confirmed and this Manager satisfies both minimums.</param>
/// <param name="ReleaseFailure">Why the advertised release is not eligible.</param>
public sealed record EngineUpdate(
    EngineVersionStatus Status,
    string? InstalledVersion,
    string? StableVersion,
    bool LocallyModified,
    bool EligibleForPreparation,
    Failure? ReleaseFailure);

/// <param name="Download">The official address for a person to open; the Manager does not download itself.</param>
public sealed record ManagerUpdate(
    ManagerUpdateStatus Status,
    string CurrentVersion,
    string? LatestVersion,
    string? MinimumSupportedVersion,
    Uri? Download,
    Failure? ReleaseFailure);

public sealed record UpdateReport(EngineUpdate Engine, ManagerUpdate Manager);

/// <summary>
/// Reads the catalog and confirms the advertised releases. Without a catalog there is no report at all, so a
/// failure can never read as "up to date".
/// </summary>
public sealed class UpdateChecker
{
    private readonly GitHubTransport _transport;
    private readonly GitHubReleases _releases;
    private readonly string _managerVersion;

    public UpdateChecker(GitHubTransport transport) : this(transport, ManagerInfo.Version) { }

    internal UpdateChecker(GitHubTransport transport, string managerVersion)
    {
        _transport = transport;
        _releases = new(transport);
        _managerVersion = managerVersion;
    }

    public async Task<Result<UpdateCatalog>> FetchCatalogAsync(
        IProgress<OperationProgress>? progress = null, CancellationToken token = default)
    {
        progress?.Report(new(OperationStage.CheckingCatalog));
        try
        {
            var data = await _transport.GetBytesAsync(RequestKind.Catalog, OfficialRepository.Catalog,
                UpdateCatalog.MaxSize, _transport.Timeouts.Catalog, token).ConfigureAwait(false);
            return UpdateCatalog.Parse(data);
        }
        catch (OperationFailedException e)
        {
            return Result<UpdateCatalog>.Failed(e.Failure);
        }
    }

    /// <param name="local">A local inspection, or null to check releases only.</param>
    public async Task<Result<UpdateReport>> CheckAsync(
        InspectionReport? local = null, IProgress<OperationProgress>? progress = null,
        CancellationToken token = default)
    {
        var fetched = await FetchCatalogAsync(progress, token).ConfigureAwait(false);
        if (!fetched.Succeeded) return Result<UpdateReport>.Failed(fetched.Failure!);
        var catalog = fetched.Value!;

        var managerFailure = catalog.Manager is null ? null : await Confirm(async () =>
        {
            progress?.Report(new(OperationStage.CheckingRelease));
            await _releases.ManagerAsync(catalog.Manager, token).ConfigureAwait(false);
        }).ConfigureAwait(false);

        bool tooOld = TooOldFor(catalog) is not null;
        Failure? engineFailure = null;
        bool confirmed = false;
        if (catalog.Engine is { } advertised)
        {
            engineFailure = TooOldFor(catalog) ?? await Confirm(async () =>
            {
                var package = await _releases.EngineAsync(advertised, progress, token).ConfigureAwait(false);
                confirmed = true;
                if (TooOldFor(package.Manifest) is { } old)
                {
                    tooOld = true;
                    throw new OperationFailedException(old.Kind, old.Detail);
                }
            }).ConfigureAwait(false);
        }

        if (token.IsCancellationRequested)
            return Result<UpdateReport>.Failed(new(FailureKind.Cancelled, "cancelled"));
        progress?.Report(new(OperationStage.Completed));
        return Result<UpdateReport>.Ok(new(
            Engine(catalog.Engine, local, engineFailure, confirmed),
            Manager(catalog.Manager, tooOld, managerFailure)));
    }

    private static async Task<Failure?> Confirm(Func<Task> check)
    {
        try
        {
            await check().ConfigureAwait(false);
            return null;
        }
        catch (OperationFailedException e)
        {
            return e.Failure;
        }
    }

    /// <summary>The catalog's minimum, checked before anything of the release is requested.</summary>
    internal Failure? TooOldFor(UpdateCatalog catalog) =>
        catalog.Manager is { } manager ? TooOld(manager.MinimumSupportedVersion, "the update catalog") : null;

    /// <summary>The minimum of the selected engine release.</summary>
    internal Failure? TooOldFor(ReleaseManifest manifest) =>
        TooOld(manifest.MinimumManagerVersion, $"engine {manifest.Version}");

    private Failure? TooOld(string minimum, string source) =>
        ProductVersion.Parse(_managerVersion) < ProductVersion.Parse(minimum)
            ? new(FailureKind.ManagerTooOld, $"{source} requires Manager {minimum} or newer; this is {_managerVersion}")
            : null;

    private ManagerUpdate Manager(ManagerRelease? advertised, bool tooOld, Failure? failure)
    {
        var current = ProductVersion.Parse(_managerVersion);
        var status = tooOld ? ManagerUpdateStatus.UpdateRequired
            : advertised is null ? ManagerUpdateStatus.NoStableRelease
            : current < ProductVersion.Parse(advertised.Version) ? ManagerUpdateStatus.UpdateAvailable
            : current > ProductVersion.Parse(advertised.Version) ? ManagerUpdateStatus.LocalNewerThanStable
            : failure is null ? ManagerUpdateStatus.UpToDate
            : ManagerUpdateStatus.RemoteUnverified;
        bool offer = status is ManagerUpdateStatus.UpdateAvailable or ManagerUpdateStatus.UpdateRequired;
        var download = !offer ? null
            : advertised is not null && failure is null && current < ProductVersion.Parse(advertised.Version)
                ? OfficialRepository.Download(advertised.ReleaseTag, advertised.DownloadFileName)
                : OfficialRepository.ReleasesPage;
        return new(status, _managerVersion, advertised?.Version, advertised?.MinimumSupportedVersion,
            download, failure);
    }

    /// <param name="confirmed">The advertised release was looked up and found as described.</param>
    internal static EngineUpdate Engine(
        EngineRelease? advertised, InspectionReport? local, Failure? failure, bool confirmed)
    {
        var (status, installed, modified) = Local(local);
        if (advertised is null)
            return new(EngineVersionStatus.NoStableRelease, installed, null, modified, false, null);

        if (status is null)
        {
            var mine = ProductVersion.Parse(installed!);
            var stable = ProductVersion.Parse(advertised.Version);
            status = mine < stable ? EngineVersionStatus.UpdateAvailable
                : mine > stable ? EngineVersionStatus.LocalNewerThanStable
                : confirmed ? EngineVersionStatus.UpToDate
                : EngineVersionStatus.RemoteUnverified;
        }
        return new(status.Value, installed, advertised.Version, modified, failure is null, failure);
    }

    /// <summary>A null status means: a Neo Classic of a known version, to be compared.</summary>
    private static (EngineVersionStatus? Status, string? Version, bool Modified) Local(InspectionReport? report)
    {
        if (report is null) return (EngineVersionStatus.NotCompared, null, false);
        if (report.Outcome != InspectionOutcome.Completed)
            return (EngineVersionStatus.LocalVersionUnknown, null, false);
        if (report.Deforum == DeforumState.NotDetected) return (EngineVersionStatus.NotInstalled, null, false);
        if (report.Deforum != DeforumState.Single || report.Candidates.Count != 1)
            return (EngineVersionStatus.LocalVersionUnknown, null, false);

        var found = report.Candidates[0];
        bool modified = found.Integrity.State is IntegrityState.Modified or IntegrityState.Incomplete;
        return found.Identity switch
        {
            DeforumIdentity.NeoClassicRelease or DeforumIdentity.NeoClassicDevelopment
                or DeforumIdentity.NeoClassicSource when found.Version is not null => (null, found.Version, modified),
            // VERSION and one module are only a likelihood: shown, never compared.
            DeforumIdentity.NeoClassicRelease or DeforumIdentity.NeoClassicDevelopment
                or DeforumIdentity.NeoClassicSource or DeforumIdentity.NeoClassicProbable
                => (EngineVersionStatus.LocalVersionUnknown, found.Version, modified),
            _ => (EngineVersionStatus.NotNeoClassic, null, modified),
        };
    }
}
