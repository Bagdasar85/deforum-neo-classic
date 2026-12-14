using System.Text.Json.Nodes;

namespace NeoClassicManager.Core.Tests;

public sealed class UpdateCheckTests : IDisposable
{
    private readonly TestTree _tree = new();
    private readonly FakeGitHub _github = new();
    public void Dispose() => _tree.Dispose();

    private async Task<Result<UpdateReport>> Check(string? forge = null, string manager = "1.002")
    {
        using var transport = new GitHubTransport(_github);
        return await new UpdateChecker(transport, manager)
            .CheckAsync(forge is null ? null : InstallationInspector.Inspect(forge));
    }

    [Fact]
    public async Task EmptyCatalogIsANormalResultWithOneRequest()
    {
        _github.Json(FakeGitHub.Catalog, FakeGitHub.CatalogJson(null));

        var report = (await Check()).Value!;

        Assert.Equal(EngineVersionStatus.NoStableRelease, report.Engine.Status);
        Assert.Equal(ManagerUpdateStatus.NoStableRelease, report.Manager.Status);
        Assert.False(report.Engine.EligibleForPreparation);
        Assert.Null(report.Manager.Download);
        Assert.Single(_github.Requests);
    }

    [Theory]
    [InlineData("1.038", EngineVersionStatus.UpdateAvailable)]
    [InlineData("1.039", EngineVersionStatus.UpToDate)]
    [InlineData("1.040", EngineVersionStatus.LocalNewerThanStable)]
    public async Task InstalledNeoClassicIsCompared(string installed, EngineVersionStatus expected)
    {
        _github.PublishEngine();
        var webUi = _tree.Forge();
        var dir = TestTree.Upstream(webUi);
        TestTree.Write(dir, "VERSION", installed + "\n");
        TestTree.DeployMetadata(dir, new string('a', 40));

        var engine = (await Check(webUi)).Value!.Engine;

        Assert.Equal(expected, engine.Status);
        Assert.Equal((installed, "1.039"), (engine.InstalledVersion, engine.StableVersion));
        Assert.True(engine.EligibleForPreparation);
        Assert.False(engine.LocallyModified);
    }

    [Fact]
    public async Task ModifiedInstallationAndAvailableUpdateAreSeparateFacts()
    {
        _github.PublishEngine();
        _github.Json(FakeGitHub.Catalog, FakeGitHub.CatalogJson("1.040"));
        var webUi = _tree.Forge();
        var dir = TestTree.Release(webUi);
        TestTree.Write(dir, "style.css", "changed");

        var engine = (await Check(webUi)).Value!.Engine;

        Assert.Equal(EngineVersionStatus.UpdateAvailable, engine.Status);
        Assert.True(engine.LocallyModified);
    }

    [Theory]
    [InlineData("none", EngineVersionStatus.NotInstalled)]
    [InlineData("upstream", EngineVersionStatus.NotNeoClassic)]
    [InlineData("upstream with VERSION", EngineVersionStatus.NotNeoClassic)]
    [InlineData("conflicting", EngineVersionStatus.NotNeoClassic)]
    [InlineData("probable", EngineVersionStatus.LocalVersionUnknown)]
    [InlineData("neo without VERSION", EngineVersionStatus.LocalVersionUnknown)]
    [InlineData("two", EngineVersionStatus.LocalVersionUnknown)]
    public async Task OtherInstallationsAreNeverCalledOutdated(string kind, EngineVersionStatus expected)
    {
        _github.PublishEngine();
        var webUi = _tree.Forge();
        if (kind != "none")
        {
            var dir = TestTree.Upstream(webUi);
            if (kind is "upstream with VERSION" or "conflicting" or "probable")
                TestTree.Write(dir, "VERSION", "1.001\n");
            if (kind is "upstream" or "upstream with VERSION" or "conflicting")
                TestTree.GitOrigin(dir, "https://github.com/Tok/sd-forge-deforum");
            if (kind == "conflicting") TestTree.DeployMetadata(dir, new string('a', 40));
            if (kind == "probable") TestTree.Write(dir, "scripts/deforum_helpers/ui_overview.py", "#");
            if (kind == "neo without VERSION") TestTree.DeployMetadata(dir, new string('a', 40));
            if (kind == "two") TestTree.Upstream(webUi, "second");
        }

        Assert.Equal(expected, (await Check(webUi)).Value!.Engine.Status);
    }

    [Theory]
    [InlineData("1.001", "1.001", ManagerUpdateStatus.UpdateAvailable)]
    [InlineData("1.003", "1.001", ManagerUpdateStatus.UpToDate)]
    [InlineData("1.003", "1.003", ManagerUpdateStatus.UpdateRequired)]
    public async Task ManagerUpdate(string latest, string minimum, ManagerUpdateStatus expected)
    {
        _github.PublishManager(latest, minimum);

        var manager = (await Check(manager: latest == "1.003" && minimum == "1.001" ? "1.003" : "1.002"
            )).Value!.Manager;

        var actual = latest == "1.001" ? ManagerUpdateStatus.LocalNewerThanStable : expected;
        Assert.Equal(actual, manager.Status);
        if (expected == ManagerUpdateStatus.UpdateRequired)
            Assert.Equal(FakeGitHub.Downloads + "manager-v1.003/Neo-Classic-Manager-1.003-win-x64.exe",
                manager.Download!.AbsoluteUri);
        // The executable itself is never requested.
        Assert.DoesNotContain(_github.Requests, r => r.RequestUri!.AbsoluteUri.EndsWith(".exe"));
    }

    [Fact]
    public async Task NewerManagerIsOffered()
    {
        _github.PublishManager("1.005");

        var manager = (await Check()).Value!.Manager;

        Assert.Equal(ManagerUpdateStatus.UpdateAvailable, manager.Status);
        Assert.EndsWith("Neo-Classic-Manager-1.005-win-x64.exe", manager.Download!.AbsoluteUri);
        Assert.Null(manager.ReleaseFailure);
    }

    [Fact]
    public async Task UnpublishedManagerReleaseOffersNoDirectDownload()
    {
        _github.Json(FakeGitHub.Catalog, FakeGitHub.CatalogJson(null, "1.005"));

        var manager = (await Check()).Value!.Manager;

        Assert.Equal(FailureKind.ReleaseNotFound, manager.ReleaseFailure?.Kind);
        Assert.Equal(OfficialRepository.ReleasesPage, manager.Download);
    }

    [Fact]
    public async Task UnconfirmedManagerReleaseIsNeitherUpToDateNorAbsent()
    {
        _github.Json(FakeGitHub.Catalog, FakeGitHub.CatalogJson(null, "1.002"));

        var manager = (await Check()).Value!.Manager;

        Assert.Equal(ManagerUpdateStatus.RemoteUnverified, manager.Status);
    }

    [Fact]
    public async Task CatalogMinimumBlocksTheEngineWithoutFetchingIt()
    {
        _github.PublishEngine();
        _github.PublishManager("1.009", minimum: "1.005", engine: "1.039");

        var report = (await Check()).Value!;

        Assert.False(report.Engine.EligibleForPreparation);
        Assert.Equal(FailureKind.ManagerTooOld, report.Engine.ReleaseFailure?.Kind);
        Assert.Equal(ManagerUpdateStatus.UpdateRequired, report.Manager.Status);
        Assert.DoesNotContain(_github.Requests, r => r.RequestUri!.AbsoluteUri.Contains("engine-v"));
    }

    [Fact]
    public async Task ManifestMinimumBlocksTheEngine()
    {
        _github.PublishEngine(Contract.StableManifest(
            ("\"minimum_manager_version\": \"1.001\"", "\"minimum_manager_version\": \"1.003\"")));

        var report = (await Check()).Value!;

        Assert.False(report.Engine.EligibleForPreparation);
        Assert.Equal(FailureKind.ManagerTooOld, report.Engine.ReleaseFailure?.Kind);
        Assert.Equal(ManagerUpdateStatus.UpdateRequired, report.Manager.Status);
    }

    [Theory]
    [InlineData("catalog minimum", EngineVersionStatus.RemoteUnverified)]
    [InlineData("manifest minimum", EngineVersionStatus.UpToDate)]
    public async Task ManagerTooOldIsUpToDateOnlyIfTheReleaseWasConfirmed(string what, EngineVersionStatus expected)
    {
        _github.PublishEngine(what == "manifest minimum"
            ? Contract.StableManifest(
                ("\"minimum_manager_version\": \"1.001\"", "\"minimum_manager_version\": \"1.009\""))
            : null);
        if (what == "catalog minimum") _github.PublishManager("1.009", minimum: "1.005", engine: "1.039");
        var webUi = _tree.Forge();
        TestTree.Release(webUi);

        var engine = (await Check(webUi)).Value!.Engine;

        Assert.Equal(expected, engine.Status);
        Assert.Equal(FailureKind.ManagerTooOld, engine.ReleaseFailure?.Kind);
        Assert.False(engine.EligibleForPreparation);
    }

    [Fact]
    public async Task UnconfirmedReleaseIsNeverUpToDate()
    {
        _github.PublishEngine();
        _github.Route(FakeGitHub.Api + "releases/tags/engine-v1.039",
            () => throw new HttpRequestException(HttpRequestError.ConnectionError));
        var webUi = _tree.Forge();
        TestTree.Release(webUi);

        var engine = (await Check(webUi)).Value!.Engine;

        Assert.Equal(EngineVersionStatus.RemoteUnverified, engine.Status);
        Assert.Equal(FailureKind.NetworkUnavailable, engine.ReleaseFailure?.Kind);
        Assert.False(engine.EligibleForPreparation);
    }

    [Theory]
    [InlineData("offline", FailureKind.NetworkUnavailable)]
    [InlineData("missing", FailureKind.HttpError)]
    [InlineData("invalid", FailureKind.InvalidCatalog)]
    [InlineData("schema", FailureKind.UnsupportedCatalogSchema)]
    [InlineData("large", FailureKind.ResponseTooLarge)]
    public async Task WithoutACatalogThereIsNoReport(string what, FailureKind kind)
    {
        if (what == "offline")
            _github.Route(FakeGitHub.Catalog, () => throw new HttpRequestException(HttpRequestError.NameResolutionError));
        if (what == "invalid") _github.Json(FakeGitHub.Catalog, "{}");
        if (what == "schema") _github.Json(FakeGitHub.Catalog, "{\"schema_version\": 7}");
        if (what == "large") _github.Bytes(FakeGitHub.Catalog, new byte[UpdateCatalog.MaxSize + 1]);

        var result = await Check();

        Assert.Null(result.Value);
        Assert.Equal(kind, result.Failure?.Kind);
    }

    public static TheoryData<string> BadReleases() => new(
        "draft", "prerelease", "unpublished", "other tag", "no archive", "two archives", "case duplicate",
        "not uploaded", "asset size", "asset digest", "bad digest", "other algorithm", "manifest digest",
        "oversized asset", "commit", "no tag", "test channel", "other version", "invalid manifest");

    [Theory]
    [MemberData(nameof(BadReleases))]
    public async Task UnusableReleaseIsNotEligible(string what)
    {
        var engine = _github.PublishEngine(what switch
        {
            "test channel" => Contract.Manifest,
            "other version" => Contract.StableManifest(("1.039", "1.038")),
            "invalid manifest" => "{}",
            _ => null,
        });
        var assets = engine.Release["assets"]!.AsArray();
        var manifest = assets[0]!.AsObject();
        var archive = assets[1]!.AsObject();
        switch (what)
        {
            case "draft": engine.Release["draft"] = true; break;
            case "prerelease": engine.Release["prerelease"] = true; break;
            case "unpublished": engine.Release["published_at"] = null; break;
            case "other tag": engine.Release["tag_name"] = "engine-v1.040"; break;
            case "no archive": assets.RemoveAt(1); break;
            case "two archives": assets.Add(archive.DeepClone()); break;
            case "case duplicate":
                var copy = (JsonObject)archive.DeepClone();
                copy["name"] = Contract.FileName.ToUpperInvariant();
                assets.Add((JsonNode)copy);
                break;
            case "not uploaded": archive["state"] = "new"; break;
            case "asset size": archive["size"] = engine.Archive.Length + 1; break;
            case "asset digest": archive["digest"] = "sha256:" + new string('0', 64); break;
            case "bad digest": archive["digest"] = "sha256:abc"; break;
            case "other algorithm": archive["digest"] = "md5:" + new string('0', 32); break;
            case "manifest digest": manifest["digest"] = "sha256:" + new string('0', 64); break;
            case "oversized asset": archive["size"] = 33 * 1024 * 1024; break;
        }
        _github.Publish(engine);
        if (what == "commit")
            _github.Json(FakeGitHub.Api + "git/tags/" + new string('d', 40),
                new { @object = new { type = "commit", sha = new string('1', 40) } });
        if (what == "no tag") _github.Route(FakeGitHub.Api + "git/ref/tags/engine-v1.039",
            () => new(System.Net.HttpStatusCode.NotFound));

        var update = (await Check()).Value!.Engine;

        Assert.False(update.EligibleForPreparation);
        var expected = what switch
        {
            "asset size" or "asset digest" or "manifest digest" => FailureKind.IntegrityMismatch,
            "commit" => FailureKind.SourceCommitMismatch,
            "no tag" => FailureKind.ReleaseNotFound,
            "test channel" or "other version" or "invalid manifest" => FailureKind.InvalidManifest,
            _ => FailureKind.InvalidRelease,
        };
        Assert.Equal(expected, update.ReleaseFailure?.Kind);
        // The package itself is not downloaded during a check.
        Assert.DoesNotContain(_github.Requests, r => r.RequestUri!.AbsolutePath.EndsWith(".zip"));
    }

    [Fact]
    public async Task AbsentDigestIsAccepted()
    {
        var engine = _github.PublishEngine();
        foreach (var asset in engine.Release["assets"]!.AsArray()) asset!.AsObject()["digest"] = null;
        _github.Publish(engine);

        Assert.True((await Check()).Value!.Engine.EligibleForPreparation);
    }

    [Fact]
    public async Task CancelledCheckIsNotCompleted()
    {
        _github.PublishEngine();
        using var transport = new GitHubTransport(_github);
        using var cancel = new CancellationTokenSource();
        var hook = new Hook(p => { if (p.Stage == OperationStage.ValidatingManifest) cancel.Cancel(); });

        var result = await new UpdateChecker(transport, "1.002").CheckAsync(null, hook, cancel.Token);

        Assert.Equal(FailureKind.Cancelled, result.Failure?.Kind);
        Assert.DoesNotContain(hook.Seen, p => p.Stage == OperationStage.Completed);
    }
}
