using System.Security.Cryptography;
using System.Text.Json;

namespace NeoClassicManager.Core.Tests;

public sealed class PackagePreparationTests : IDisposable
{
    private readonly TestTree _tree = new();
    private readonly FakeGitHub _github = new();
    private readonly string _work;
    private readonly string _files;

    public PackagePreparationTests()
    {
        _work = _tree.Dir("work");
        _files = _tree.Dir("files");
    }

    public void Dispose() => _tree.Dispose();

    private PackageService Service(string? root = null, string manager = "1.002") =>
        new(new GitHubTransport(_github), manager, root ?? _work);

    private Result<PreparedPackage> Local(
        IProgress<OperationProgress>? progress = null, CancellationToken token = default, string? manifest = null,
        string? root = null)
    {
        var (archive, manifestPath) = Contract.Write(_files, manifest: manifest);
        return Service(root).PrepareLocal(archive, manifestPath, progress, token);
    }

    private static List<(string Path, long Size, string Sha256)> ManifestFiles() =>
        JsonDocument.Parse(Contract.Manifest).RootElement.GetProperty("files").EnumerateArray()
            .Select(f => (f.GetProperty("path").GetString()!, f.GetProperty("size_bytes").GetInt64(),
                f.GetProperty("sha256").GetString()!)).ToList();

    private string Operation() => Assert.Single(Directory.GetDirectories(_work));

    private void NothingLeft() => Assert.Empty(Directory.GetFileSystemEntries(_work));

    private static void AssertContent(PreparedPackage package)
    {
        var expected = ManifestFiles();
        var written = Directory.GetFiles(package.ContentDirectory, "*", SearchOption.AllDirectories);
        Assert.Equal(expected.Count, written.Length);
        foreach (var (path, size, sha256) in expected)
        {
            var data = File.ReadAllBytes(Path.Combine(package.ContentDirectory, path));
            Assert.Equal(size, data.Length);
            Assert.Equal(sha256, Convert.ToHexStringLower(SHA256.HashData(data)));
        }
    }

    [Fact]
    public async Task OfficialStableReleaseIsPrepared()
    {
        var engine = _github.PublishEngine();
        var hook = new Hook();

        var result = await Service().PrepareStableAsync(hook);

        using var package = result.Value!;
        Assert.True(result.Succeeded, result.Failure?.Detail);
        Assert.Equal(PackageOrigin.OfficialStableRelease, package.Origin);
        AssertContent(package);
        Assert.Equal(engine.ManifestBytes, File.ReadAllBytes(package.ManifestPath));
        Assert.Equal(engine.Archive, File.ReadAllBytes(package.ArchivePath));
        Assert.False(File.Exists(Path.Combine(package.ContentDirectory, ".deforum-release.json")));
        Assert.Equal(Operation(), package.WorkDirectory);
        Assert.Equal(
            [OperationStage.CheckingCatalog, OperationStage.CheckingRelease, OperationStage.DownloadingManifest,
             OperationStage.ValidatingManifest, OperationStage.DownloadingPackage, OperationStage.VerifyingArchive,
             OperationStage.PreparingFiles, OperationStage.Completed],
            hook.Seen.Select(p => p.Stage).Distinct());
        Assert.Contains(hook.Seen, p => p.Stage == OperationStage.DownloadingPackage
            && p.BytesDone == engine.Archive.Length && p.BytesTotal == engine.Archive.Length);

        Assert.Null(package.Delete());
        NothingLeft();
    }

    [Fact]
    public async Task NoReleaseCreatesNothing()
    {
        _github.Json(FakeGitHub.Catalog, FakeGitHub.CatalogJson(null));

        var result = await Service().PrepareStableAsync();

        Assert.Equal(FailureKind.NoStableRelease, result.Failure?.Kind);
        Assert.Single(_github.Requests);
        NothingLeft();
    }

    [Theory]
    [InlineData("test channel", FailureKind.InvalidManifest)]
    [InlineData("manager too old", FailureKind.ManagerTooOld)]
    public async Task ArchiveIsNotDownloadedForAnUnusableManifest(string what, FailureKind kind)
    {
        _github.PublishEngine(what == "test channel" ? Contract.Manifest : Contract.StableManifest(
            ("\"minimum_manager_version\": \"1.001\"", "\"minimum_manager_version\": \"2.000\"")));

        var result = await Service().PrepareStableAsync();

        Assert.Equal(kind, result.Failure?.Kind);
        Assert.DoesNotContain(_github.Requests, r => r.RequestUri!.AbsolutePath.EndsWith(".zip"));
        NothingLeft();
    }

    [Theory]
    [InlineData("short", FailureKind.IntegrityMismatch)]
    [InlineData("long", FailureKind.ResponseTooLarge)]
    [InlineData("altered", FailureKind.IntegrityMismatch)]
    [InlineData("broken", FailureKind.NetworkUnavailable)]
    [InlineData("stalled", FailureKind.Timeout)]
    [InlineData("cancelled", FailureKind.Cancelled)]
    [InlineData("elsewhere", FailureKind.UnsafeRedirect)]
    public async Task FailedDownloadLeavesNothing(string what, FailureKind kind)
    {
        var engine = _github.PublishEngine();
        var storage = FakeGitHub.Storage + "asset/" + Contract.FileName;
        var data = engine.Archive;
        using var cancel = new CancellationTokenSource();
        switch (what)
        {
            case "short": _github.Bytes(storage, data[..^1]); break;
            case "long": _github.Bytes(storage, [.. data, 0]); break;
            case "altered": _github.Bytes(storage, [.. data[..^1], (byte)(data[^1] ^ 1)]); break;
            case "broken": _github.Body(storage, new StalledStream(data[..100], new IOException("reset"))); break;
            case "stalled":
            case "cancelled": _github.Body(storage, new StalledStream(data[..100])); break;
            case "elsewhere":
                _github.Redirect(FakeGitHub.Downloads + "engine-v1.039/" + Contract.FileName,
                    "https://example.com/package.zip");
                break;
        }
        var hook = new Hook(p =>
        {
            if (what == "cancelled" && p.Stage == OperationStage.DownloadingPackage && p.BytesDone > 0)
                cancel.Cancel();
        });
        using var transport = new GitHubTransport(_github,
            new TransportTimeouts { ArchiveInactivity = TimeSpan.FromMilliseconds(what == "stalled" ? 200 : 30000) });

        var result = await new PackageService(transport, "1.002", _work)
            .PrepareStableAsync(hook, cancel.Token);

        Assert.Null(result.Value);
        Assert.Equal(kind, result.Failure?.Kind);
        Assert.Null(result.Failure!.CleanupError);
        Assert.DoesNotContain(hook.Seen, p => p.Stage == OperationStage.Completed);
        NothingLeft();
    }

    [Fact]
    public void LocalPackageIsMarkedAndForgeStaysUntouched()
    {
        var webUi = _tree.Forge();
        TestTree.Release(webUi);
        var forge = Path.GetDirectoryName(webUi)!;
        List<string> Files() => Directory.GetFiles(forge, "*", SearchOption.AllDirectories)
            .Select(f => f + File.GetLastWriteTimeUtc(f).Ticks).Order().ToList();
        var before = Files();

        using var first = Local().Value!;
        using var second = Local().Value!;

        Assert.Equal(PackageOrigin.LocalFiles, first.Origin);
        Assert.NotEqual(first.WorkDirectory, second.WorkDirectory);
        AssertContent(first);
        Assert.Null(first.Delete());
        Assert.False(Directory.Exists(first.WorkDirectory));
        AssertContent(second);
        Assert.Equal(before, Files());
        Assert.Empty(_github.Requests);
    }

    [Fact]
    public void ConsumedContentIsNotACleanupFailure()
    {
        var package = Local().Value!;
        Directory.Move(package.ContentDirectory, Path.Combine(_tree.Base, "installed"));

        Assert.Null(package.Delete());
        NothingLeft();
    }

    [Fact]
    public void KeptPackageStays()
    {
        var package = Local().Value!;
        package.Keep();
        package.Dispose();

        AssertContent(package);
    }

    [Fact]
    public void CancellationDuringExtraction()
    {
        using var cancel = new CancellationTokenSource();
        var hook = new Hook(p =>
        {
            if (p.Stage == OperationStage.PreparingFiles && p.FilesDone == 5) cancel.Cancel();
        });

        var result = Local(hook, cancel.Token);

        Assert.Equal(FailureKind.Cancelled, result.Failure?.Kind);
        Assert.DoesNotContain(hook.Seen, p => p.Stage == OperationStage.Completed);
        NothingLeft();
    }

    [Fact]
    public void FailureAfterSomeFilesWereWritten()
    {
        var last = ManifestFiles()[^1];
        var hook = new Hook();

        var result = Local(hook, manifest: Contract.Manifest.Replace(last.Sha256, new string('0', 64)));

        Assert.Equal(FailureKind.IntegrityMismatch, result.Failure?.Kind);
        Assert.Equal(ManifestFiles().Count - 1,
            hook.Seen.Count(p => p.Stage == OperationStage.PreparingFiles && p.FilesDone > 0));
        NothingLeft();
    }

    [Theory]
    [InlineData("changed")]
    [InlineData("added")]
    public void FilesAlteredBeforeCompletionAreNotAccepted(string what)
    {
        var hook = new Hook(p =>
        {
            if (p.Stage != OperationStage.PreparingFiles || p.FilesDone != p.FilesTotal) return;
            var content = Path.Combine(Operation(), "verified-content");
            File.WriteAllText(Path.Combine(content, what == "changed" ? "VERSION" : "extra.py"), "other");
        });

        var result = Local(hook);

        Assert.Equal(FailureKind.IntegrityMismatch, result.Failure?.Kind);
        // What this operation did not create is left alone and reported.
        Assert.Equal(what == "added", result.Failure!.CleanupError is not null);
        if (what == "added")
            Assert.Equal("other", File.ReadAllText(Path.Combine(Operation(), "verified-content", "extra.py")));
    }

    [Fact]
    public void ExistingDestinationIsNeverOverwritten()
    {
        var next = ManifestFiles()[1].Path;
        var hook = new Hook(p =>
        {
            if (p.Stage == OperationStage.PreparingFiles && p.FilesDone == 1)
                File.WriteAllText(Path.Combine(Operation(), "verified-content", next), "foreign");
        });

        var result = Local(hook);

        Assert.Equal(FailureKind.FileSystem, result.Failure?.Kind);
        Assert.NotNull(result.Failure!.CleanupError);
        var content = Path.Combine(Operation(), "verified-content");
        Assert.Equal("foreign", File.ReadAllText(Path.Combine(content, next)));
        Assert.Single(Directory.GetFiles(Operation(), "*", SearchOption.AllDirectories));
    }

    [Fact]
    public void RedirectedDestinationIsNotFollowed()
    {
        var outside = _tree.Dir("outside");
        var hook = new Hook(p =>
        {
            if (p.Stage == OperationStage.PreparingFiles && p.FilesDone == 1)
                _tree.Junction(Path.Combine(Operation(), "verified-content", "scripts"), outside);
        });

        var result = Local(hook);

        Assert.Equal(FailureKind.FileSystem, result.Failure?.Kind);
        Assert.NotNull(result.Failure!.CleanupError);
        Assert.Empty(Directory.GetFileSystemEntries(outside));
    }

    [Theory]
    [InlineData("junction")]
    [InlineData("below junction")]
    [InlineData("forge")]
    [InlineData("file")]
    public void UnsafeWorkingRootIsRefused(string what)
    {
        var target = _tree.Dir("target");
        var root = what switch
        {
            "junction" => _tree.Junction(Path.Combine(_tree.Base, "link"), target),
            "below junction" => Path.Combine(_tree.Junction(Path.Combine(_tree.Base, "link"), target), "work"),
            "forge" => Path.Combine(_tree.Forge(), "tmp"),
            _ => TestTree.Write(_tree.Base, "plain", "x"),
        };

        var result = Local(root: root);

        Assert.Equal(FailureKind.FileSystem, result.Failure?.Kind);
        Assert.Empty(Directory.GetFileSystemEntries(target));
        if (what == "forge") Assert.False(Directory.Exists(root));
    }

    [Fact]
    public void CleanupFailureIsReported()
    {
        FileStream? held = null;
        using var cancel = new CancellationTokenSource();
        var hook = new Hook(p =>
        {
            if (p.Stage != OperationStage.PreparingFiles || p.FilesDone != 3) return;
            var file = Path.Combine(Operation(), "verified-content", ManifestFiles()[0].Path);
            held = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.None);
            cancel.Cancel();
        });

        var result = Local(hook, cancel.Token);
        using (held)
        {
            Assert.Null(result.Value);
            Assert.Equal(FailureKind.Cancelled, result.Failure?.Kind);
            Assert.Contains(Operation(), result.Failure!.CleanupError);
            Assert.Single(Directory.GetFiles(Operation(), "*", SearchOption.AllDirectories));
        }
    }
}
