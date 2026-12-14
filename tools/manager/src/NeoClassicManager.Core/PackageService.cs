using System.Security.Cryptography;

namespace NeoClassicManager.Core;

public enum PackageOrigin
{
    /// <summary>A published stable release of the official repository, confirmed online.</summary>
    OfficialStableRelease,
    /// <summary>Files chosen on this computer, for development. Not eligible as an online installation.</summary>
    LocalFiles,
}

/// <summary>
/// A verified and extracted package in its own temporary directory. Whoever holds it owns the directory:
/// dispose it when the content has been consumed. Files moved out of it beforehand are simply gone and are not
/// an error. Verification is a snapshot; a later installer has to check what it installs.
/// </summary>
public sealed class PreparedPackage : IDisposable
{
    private readonly OperationDirectory _operation;
    private bool _finished;

    internal PreparedPackage(
        OperationDirectory operation, ReleaseManifest manifest, string manifestSha256, PackageOrigin origin)
    {
        _operation = operation;
        Manifest = manifest;
        ManifestSha256 = manifestSha256;
        Origin = origin;
    }

    public ReleaseManifest Manifest { get; }
    public PackageOrigin Origin { get; }

    /// <summary>Of the manifest bytes as received: the identity of this package.</summary>
    public string ManifestSha256 { get; }

    /// <summary>False once the directory was removed or given up.</summary>
    internal bool IsOwned => !_finished;

    public string WorkDirectory => _operation.Path;
    public string ArchivePath => _operation.FullPath(Manifest.ArchiveFileName);

    /// <summary>The manifest exactly as received, for the installation metadata written later.</summary>
    public string ManifestPath => _operation.FullPath(PackageService.ManifestName(Manifest));

    /// <summary>The managed files only; no installation metadata.</summary>
    public string ContentDirectory => _operation.FullPath(PackageService.ContentName);

    /// <summary>Why the last removal was incomplete, or null.</summary>
    public string? CleanupError { get; private set; }

    /// <summary>Removes the directory. Null on success, otherwise what was left behind.</summary>
    public string? Delete()
    {
        if (!_finished) CleanupError = _operation.Delete();
        _finished = true;
        return CleanupError;
    }

    /// <summary>Gives up ownership: the directory stays until somebody removes it.</summary>
    public void Keep()
    {
        if (!_finished) _operation.Keep();
        _finished = true;
    }

    public void Dispose() => Delete();
}

/// <summary>
/// Downloads and prepares an engine package. It never touches a Forge installation and runs nothing it
/// downloads. A package is returned only after every check has passed.
/// </summary>
public sealed class PackageService
{
    internal const string ContentName = "verified-content";

    private readonly GitHubTransport _transport;
    private readonly GitHubReleases _releases;
    private readonly UpdateChecker _checker;
    private readonly string _root;

    public PackageService(GitHubTransport transport)
        : this(transport, ManagerInfo.Version, OperationDirectory.DefaultRoot) { }

    internal PackageService(GitHubTransport transport, string managerVersion, string workRoot)
    {
        _transport = transport;
        _releases = new(transport);
        _checker = new(transport, managerVersion);
        _root = workRoot;
    }

    internal static string ManifestName(ReleaseManifest manifest) =>
        $"{ReleaseManifest.ArtifactPrefix}-{manifest.Version}.manifest.json";

    /// <summary>The stable engine release the catalog currently advertises, if this Manager may use it.</summary>
    public async Task<Result<PreparedPackage>> PrepareStableAsync(
        IProgress<OperationProgress>? progress = null, CancellationToken token = default)
    {
        var fetched = await _checker.FetchCatalogAsync(progress, token).ConfigureAwait(false);
        if (!fetched.Succeeded) return Result<PreparedPackage>.Failed(fetched.Failure!);
        var catalog = fetched.Value!;
        if (catalog.Engine is null)
            return Result<PreparedPackage>.Failed(
                new(FailureKind.NoStableRelease, "no stable engine release is published"));
        if (_checker.TooOldFor(catalog) is { } tooOld) return Result<PreparedPackage>.Failed(tooOld);

        OperationDirectory? operation = null;
        try
        {
            var package = await _releases.EngineAsync(catalog.Engine, progress, token).ConfigureAwait(false);
            if (_checker.TooOldFor(package.Manifest) is { } old) return Result<PreparedPackage>.Failed(old);
            var manifest = package.Manifest;

            operation = OperationDirectory.Create(_root);
            operation.Write(ManifestName(manifest), package.ManifestBytes, token);
            await DownloadArchiveAsync(operation, catalog.Engine, manifest, progress, token).ConfigureAwait(false);
            var prepared = await Task.Run(() =>
            {
                var archive = EngineArchiveVerifier.ReadLimited(
                    operation.FullPath(manifest.ArchiveFileName), ReleaseManifest.MaxArchiveSize);
                return Extract(operation, manifest, package.ManifestBytes, archive,
                    PackageOrigin.OfficialStableRelease, progress, token);
            }, token).ConfigureAwait(false);
            operation = null; // now owned by the package
            return Result<PreparedPackage>.Ok(prepared);
        }
        catch (OperationFailedException e)
        {
            return Failed(e.Failure, ref operation);
        }
        catch (OperationCanceledException)
        {
            return Failed(new(FailureKind.Cancelled, "cancelled"), ref operation);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return Failed(new(FailureKind.FileSystem, e.Message), ref operation);
        }
        finally
        {
            operation?.Delete(); // an unexpected exception is on its way out
        }
    }

    /// <summary>
    /// Verifies and extracts two local files of any channel, to exercise preparation during development. The
    /// result is marked <see cref="PackageOrigin.LocalFiles"/>.
    /// </summary>
    public Result<PreparedPackage> PrepareLocal(
        string archivePath, string manifestPath, IProgress<OperationProgress>? progress = null,
        CancellationToken token = default)
    {
        OperationDirectory? operation = null;
        try
        {
            var manifestData = EngineArchiveVerifier.ReadLimited(manifestPath, ReleaseManifest.MaxManifestSize);
            var manifest = EngineArchiveVerifier.ParseManifest(manifestData);
            var archive = EngineArchiveVerifier.ReadLimited(archivePath, ReleaseManifest.MaxArchiveSize);
            if (Path.GetFileName(archivePath) != manifest.ArchiveFileName)
                return Result<PreparedPackage>.Failed(new(FailureKind.InvalidArchive,
                    $"the archive must be named '{manifest.ArchiveFileName}'"));

            operation = OperationDirectory.Create(_root);
            operation.Write(ManifestName(manifest), manifestData, token);
            operation.Write(manifest.ArchiveFileName, archive, token);
            var prepared = Extract(
                operation, manifest, manifestData, archive, PackageOrigin.LocalFiles, progress, token);
            operation = null;
            return Result<PreparedPackage>.Ok(prepared);
        }
        catch (OperationFailedException e)
        {
            return Failed(e.Failure, ref operation);
        }
        catch (OperationCanceledException)
        {
            return Failed(new(FailureKind.Cancelled, "cancelled"), ref operation);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return Failed(new(FailureKind.FileSystem, e.Message), ref operation);
        }
        finally
        {
            operation?.Delete();
        }
    }

    private static Result<PreparedPackage> Failed(Failure failure, ref OperationDirectory? operation)
    {
        var cleanup = operation?.Delete();
        operation = null;
        return Result<PreparedPackage>.Failed(failure with { CleanupError = cleanup });
    }

    /// <summary>Written under a partial name; renamed only when size and SHA-256 are right.</summary>
    private async Task DownloadArchiveAsync(
        OperationDirectory operation, EngineRelease release, ReleaseManifest manifest,
        IProgress<OperationProgress>? progress, CancellationToken token)
    {
        var partial = manifest.ArchiveFileName + ".partial";
        long size = manifest.ArchiveSizeBytes;
        progress?.Report(new(OperationStage.DownloadingPackage, 0, size));
        using (var file = operation.CreateFile(partial))
            await _transport.DownloadAsync(RequestKind.Asset,
                OfficialRepository.Download(release.ReleaseTag, manifest.ArchiveFileName), file, size,
                _transport.Timeouts.Archive, _transport.Timeouts.ArchiveInactivity,
                received => progress?.Report(new(OperationStage.DownloadingPackage, received, size)),
                token).ConfigureAwait(false);

        var data = EngineArchiveVerifier.ReadLimited(operation.FullPath(partial), ReleaseManifest.MaxArchiveSize);
        if (data.Length != size || Convert.ToHexStringLower(SHA256.HashData(data)) != manifest.ArchiveSha256)
            throw new OperationFailedException(FailureKind.IntegrityMismatch,
                "the downloaded archive does not have the size and SHA-256 of the manifest");
        operation.Rename(partial, manifest.ArchiveFileName);
    }

    private static PreparedPackage Extract(
        OperationDirectory operation, ReleaseManifest manifest, byte[] manifestData, byte[] archive,
        PackageOrigin origin, IProgress<OperationProgress>? progress, CancellationToken token)
    {
        EngineArchiveVerifier.Verify(archive, manifest, manifest.ArchiveFileName,
            (file, content) => operation.Write($"{ContentName}/{file.Path}", content, token), progress, token);

        // What is on disk must be exactly the managed files: nothing missing, changed, added or redirected.
        var written = IntegrityInspector.Inspect(
            operation.FullPath(ContentName), manifest, new InspectionLimits(), token);
        token.ThrowIfCancellationRequested();
        if (written.State != IntegrityState.MatchesLocalManifest || written.UnmanagedFiles.Count > 0
            || written.MetadataFiles.Count > 0 || written.CacheFiles > 0)
            throw new OperationFailedException(FailureKind.IntegrityMismatch,
                "the extracted files do not match the manifest");

        var package = new PreparedPackage(
            operation, manifest, Convert.ToHexStringLower(SHA256.HashData(manifestData)), origin);
        progress?.Report(new(OperationStage.Completed));
        return package;
    }
}
