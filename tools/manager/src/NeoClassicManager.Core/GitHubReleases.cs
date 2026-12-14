using System.Security.Cryptography;
using System.Text.Json;

namespace NeoClassicManager.Core;

/// <param name="Sha256">GitHub's digest of the asset, when it reports one.</param>
internal sealed record ReleaseAsset(string Name, long Size, string? Sha256);

/// <summary>A published stable engine release whose manifest and tag have been checked.</summary>
internal sealed record EnginePackage(EngineRelease Release, ReleaseManifest Manifest, byte[] ManifestBytes);

/// <summary>
/// Release discovery by exact tag (never GitHub's "latest release", which could be the other product),
/// mirroring the online checks of validate_update_catalog.py.
/// </summary>
internal sealed class GitHubReleases(GitHubTransport transport)
{
    private const int MaxApiResponse = 4 * 1024 * 1024;

    public async Task<EnginePackage> EngineAsync(
        EngineRelease advertised, IProgress<OperationProgress>? progress, CancellationToken token)
    {
        progress?.Report(new(OperationStage.CheckingRelease));
        var assets = await PublishedAssetsAsync(advertised.ReleaseTag, token).ConfigureAwait(false);
        var manifestAsset = Asset(assets, advertised.ManifestFileName, ReleaseManifest.MaxManifestSize);
        var archiveAsset = Asset(assets,
            $"{ReleaseManifest.ArtifactPrefix}-{advertised.Version}.zip", ReleaseManifest.MaxArchiveSize);

        progress?.Report(new(OperationStage.DownloadingManifest, 0, manifestAsset.Size));
        var data = await transport.GetBytesAsync(RequestKind.Asset,
            OfficialRepository.Download(advertised.ReleaseTag, manifestAsset.Name),
            ReleaseManifest.MaxManifestSize, transport.Timeouts.Manifest, token).ConfigureAwait(false);

        progress?.Report(new(OperationStage.ValidatingManifest));
        Match(manifestAsset, data.Length, Convert.ToHexStringLower(SHA256.HashData(data)));
        if (!ReleaseManifest.TryParse(data, out var manifest, out var error))
            throw new OperationFailedException(FailureKind.InvalidManifest, error!);
        // The parser already ties the tag and the archive name to the version.
        if (manifest!.Version != advertised.Version)
            throw new OperationFailedException(FailureKind.InvalidManifest,
                $"manifest is version {manifest.Version}, the catalog advertises {advertised.Version}");
        if (manifest.Channel != "stable")
            throw new OperationFailedException(FailureKind.InvalidManifest,
                $"manifest channel is {manifest.Channel}, not stable");
        Match(archiveAsset, manifest.ArchiveSizeBytes, manifest.ArchiveSha256);

        var commit = await TagCommitAsync(advertised.ReleaseTag, token).ConfigureAwait(false);
        if (commit != manifest.SourceCommit)
            throw new OperationFailedException(FailureKind.SourceCommitMismatch,
                $"tag {advertised.ReleaseTag} points to {commit}, the package was built from {manifest.SourceCommit}");
        return new(advertised, manifest, data);
    }

    /// <summary>
    /// Confirms that the advertised Manager executable is published. Presence only: its content and publisher
    /// are not verified, and it is never downloaded here.
    /// </summary>
    public async Task ManagerAsync(ManagerRelease advertised, CancellationToken token)
    {
        var assets = await PublishedAssetsAsync(advertised.ReleaseTag, token).ConfigureAwait(false);
        Asset(assets, advertised.DownloadFileName, long.MaxValue);
    }

    private async Task<List<JsonElement>> PublishedAssetsAsync(string tag, CancellationToken token)
    {
        using var document = await JsonAsync($"releases/tags/{tag}",
            $"no published release for {tag}; a tag or a draft is not a release", token).ConfigureAwait(false);
        var release = document.RootElement;
        Require(release.ValueKind == JsonValueKind.Object, "unexpected release response");
        Require(Text(release, "tag_name") == tag, $"GitHub returned another tag for {tag}");
        Require(release.TryGetProperty("draft", out var draft) && draft.ValueKind == JsonValueKind.False
            && !string.IsNullOrEmpty(Text(release, "published_at")), $"the release for {tag} is a draft");
        Require(release.TryGetProperty("prerelease", out var pre) && pre.ValueKind == JsonValueKind.False,
            $"the release for {tag} is a prerelease");
        Require(release.TryGetProperty("assets", out var assets) && assets.ValueKind == JsonValueKind.Array,
            "release has no asset list");
        return assets.EnumerateArray().Select(a => a.Clone()).ToList();
    }

    private static ReleaseAsset Asset(List<JsonElement> assets, string name, long limit)
    {
        var matches = assets.Where(a => a.ValueKind == JsonValueKind.Object
            && string.Equals(Text(a, "name"), name, StringComparison.OrdinalIgnoreCase)).ToList();
        Require(matches.Count > 0, $"release has no asset {name}");
        Require(matches.Count == 1 && Text(matches[0], "name") == name, $"ambiguous asset {name}");
        var asset = matches[0];
        Require(Text(asset, "state") == "uploaded", $"asset {name} is not completely uploaded");
        Require(asset.TryGetProperty("id", out var id) && id.ValueKind == JsonValueKind.Number
            && id.TryGetInt64(out var number) && number > 0, $"asset {name} has no usable id");
        Require(asset.TryGetProperty("size", out var size) && size.ValueKind == JsonValueKind.Number
            && size.TryGetInt64(out var bytes) && bytes > 0 && bytes <= limit,
            $"asset {name} is empty or exceeds the size limit");

        string? sha256 = null;
        if (asset.TryGetProperty("digest", out var digest) && digest.ValueKind != JsonValueKind.Null)
        {
            const string prefix = "sha256:";
            var value = digest.ValueKind == JsonValueKind.String ? digest.GetString()! : "";
            Require(value.StartsWith(prefix, StringComparison.Ordinal) && value.Length == prefix.Length + 64
                && value[prefix.Length..].All(char.IsAsciiHexDigit), $"asset {name} has an unusable digest");
            sha256 = value[prefix.Length..].ToLowerInvariant();
        }
        return new(name, asset.GetProperty("size").GetInt64(), sha256);
    }

    private static void Match(ReleaseAsset asset, long size, string sha256)
    {
        if (asset.Size != size)
            throw new OperationFailedException(FailureKind.IntegrityMismatch,
                $"{asset.Name}: GitHub reports {asset.Size} bytes, expected {size}");
        if (asset.Sha256 is not null && asset.Sha256 != sha256)
            throw new OperationFailedException(FailureKind.IntegrityMismatch,
                $"{asset.Name}: SHA-256 differs from GitHub's digest");
    }

    /// <summary>Annotated tags are followed to the commit.</summary>
    private async Task<string> TagCommitAsync(string tag, CancellationToken token)
    {
        var path = $"git/ref/tags/{tag}";
        for (int depth = 0; depth < 6; depth++)
        {
            using var document = await JsonAsync(path, $"tag {tag} does not exist", token).ConfigureAwait(false);
            var root = document.RootElement;
            Require(root.ValueKind == JsonValueKind.Object && root.TryGetProperty("object", out var target)
                && target.ValueKind == JsonValueKind.Object, $"unexpected response for tag {tag}");
            var type = Text(root.GetProperty("object"), "type");
            var sha = Text(root.GetProperty("object"), "sha") ?? "";
            Require(sha.Length is 40 or 64 && sha.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f'),
                $"unexpected object id for tag {tag}");
            if (type == "commit") return sha;
            Require(type == "tag", $"tag {tag} does not point to a commit");
            path = $"git/tags/{sha}";
        }
        throw new OperationFailedException(FailureKind.InvalidRelease, $"tag {tag} is nested too deeply");
    }

    private async Task<JsonDocument> JsonAsync(string path, string notFound, CancellationToken token)
    {
        byte[] data;
        try
        {
            data = await transport.GetBytesAsync(RequestKind.Api, OfficialRepository.Api(path), MaxApiResponse,
                transport.Timeouts.Api, token).ConfigureAwait(false);
        }
        catch (OperationFailedException e) when (e.Status == 404)
        {
            throw new OperationFailedException(FailureKind.ReleaseNotFound, notFound);
        }
        try
        {
            return JsonDocument.Parse(data, new JsonDocumentOptions { AllowDuplicateProperties = false });
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException)
        {
            throw new OperationFailedException(FailureKind.InvalidResponse, "GitHub did not return usable JSON");
        }
    }

    private static string? Text(JsonElement owner, string name)
    {
        if (!owner.TryGetProperty(name, out var value) || value.ValueKind != JsonValueKind.String) return null;
        try
        {
            return value.GetString();
        }
        catch (InvalidOperationException) // unpaired surrogate escape
        {
            return null;
        }
    }

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new OperationFailedException(FailureKind.InvalidRelease, message);
    }
}
