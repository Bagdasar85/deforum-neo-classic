using System.Text;
using System.Text.Json;

namespace NeoClassicManager.Core.Tests;

public sealed class ArchiveContractTests : IDisposable
{
    private readonly TestTree _tree = new();
    public void Dispose() => _tree.Dispose();

    public static TheoryData<string> Names() => new(Contract.Cases.Select(c => c.GetProperty("name").GetString()!));

    /// <summary>The verdicts come from tools/release/verify_release.py, apart from the documented differences.</summary>
    [Theory]
    [MemberData(nameof(Names))]
    public void SameVerdictAsPythonVerifier(string name)
    {
        var c = Contract.Cases.Single(x => x.GetProperty("name").GetString() == name);
        var archive = Contract.Apply(Contract.Archive, c.GetProperty("archive"));
        var manifestData = Contract.Apply(Encoding.ASCII.GetBytes(Contract.Manifest), c.GetProperty("manifest"));
        bool python = c.GetProperty("valid").GetBoolean();
        bool expected = c.TryGetProperty("csharp", out var stricter) ? stricter.GetBoolean() : python;
        Assert.True(python || !expected, "the Manager may only be stricter than Python");

        var directory = _tree.Dir("case");
        var path = Path.Combine(directory, c.GetProperty("fileName").GetString()!);
        File.WriteAllBytes(path, archive);
        File.WriteAllBytes(Path.Combine(directory, "manifest.json"), manifestData);
        var result = EngineArchiveVerifier.VerifyFiles(path, Path.Combine(directory, "manifest.json"));

        Assert.True(result.Succeeded == expected, $"{name}: expected valid={expected}, got {result.Failure}");
        // A broken container has to be rejected by its own check, not by the outer hash.
        if (result.Failure is { } failure && !name.StartsWith("wrong archive", StringComparison.Ordinal))
            Assert.DoesNotContain("archive SHA-256", failure.Detail);
    }

    [Theory]
    [InlineData("deflate truncated by one byte")]
    [InlineData("deflate trailing bytes")]
    [InlineData("deflate second stream")]
    [InlineData("deflate no final block")]
    [InlineData("empty file unterminated")]
    public void StreamEndIsCheckedAsPythonChecksIt(string name)
    {
        var c = Contract.Cases.Single(x => x.GetProperty("name").GetString() == name);
        var manifest = Contract.Apply(Encoding.ASCII.GetBytes(Contract.Manifest), c.GetProperty("manifest"));
        Assert.True(ReleaseManifest.TryParse(manifest, out var parsed, out _));

        var failure = Assert.Throws<OperationFailedException>(() => EngineArchiveVerifier.Verify(
            Contract.Apply(Contract.Archive, c.GetProperty("archive")), parsed!, Contract.FileName,
            null, null, default));

        Assert.Contains("compressed data does not match", failure.Message);
    }

    [Fact]
    public void OversizedArchiveAndCancellationAreReported()
    {
        var (archive, manifest) = Contract.Write(_tree.Dir("files"));
        using var cancel = new CancellationTokenSource();
        var hook = new Hook(p => { if (p.FilesDone == 3) cancel.Cancel(); });
        var cancelled = EngineArchiveVerifier.VerifyFiles(archive, manifest, hook, cancel.Token);
        Assert.Equal(FailureKind.Cancelled, cancelled.Failure?.Kind);
        Assert.DoesNotContain(hook.Seen, p => p.Stage == OperationStage.Completed);

        using (var stream = new FileStream(archive, FileMode.Open)) stream.SetLength(32 * 1024 * 1024 + 1);
        var oversized = EngineArchiveVerifier.VerifyFiles(archive, manifest);
        Assert.Contains("size limit", oversized.Failure?.Detail);
    }
}

public sealed class CatalogTests
{
    public static TheoryData<string> Names()
    {
        using var document = Cases();
        return new(document.RootElement.EnumerateArray().Select(c => c.GetProperty("name").GetString()!));
    }

    private static JsonDocument Cases() => JsonDocument.Parse(
        File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Fixtures", "catalog-contract.json")));

    [Theory]
    [MemberData(nameof(Names))]
    public void SameVerdictAsPythonValidator(string name)
    {
        using var document = Cases();
        var c = document.RootElement.EnumerateArray().Single(x => x.GetProperty("name").GetString() == name);
        // The fixture is ASCII JSON; a case holding a lone surrogate cannot be read back as a string.
        var result = UpdateCatalog.Parse(Encoding.UTF8.GetBytes(c.GetProperty("text").GetString()!));

        Assert.True(result.Succeeded == c.GetProperty("valid").GetBoolean(), $"{name}: {result.Failure}");
    }

    [Theory]
    [InlineData(null, null)]
    [InlineData("1.039", null)]
    [InlineData(null, "1.002")]
    [InlineData("1.039", "1.002")]
    public void EachProductIsIndependentlyAvailable(string? engine, string? manager)
    {
        var catalog = UpdateCatalog.Parse(Encoding.UTF8.GetBytes(FakeGitHub.CatalogJson(engine, manager))).Value!;

        Assert.Equal(engine, catalog.Engine?.Version);
        Assert.Equal(manager, catalog.Manager?.Version);
    }

    [Fact]
    public void UnsupportedSchemaIsNotCalledMalformed()
    {
        FailureKind? Kind(string text) => UpdateCatalog.Parse(Encoding.UTF8.GetBytes(text)).Failure?.Kind;

        Assert.Equal(FailureKind.UnsupportedCatalogSchema, Kind("{\"schema_version\": 2, \"products\": []}"));
        Assert.Equal(FailureKind.InvalidCatalog, Kind("{\"schema_version\": \"2\"}"));
        Assert.Equal(FailureKind.InvalidCatalog, Kind("not json"));
    }

    [Fact]
    public void SizeLimitAndInvalidUtf8()
    {
        var padded = FakeGitHub.CatalogJson(null) + new string(' ', UpdateCatalog.MaxSize);
        Assert.False(UpdateCatalog.Parse(Encoding.UTF8.GetBytes(padded)).Succeeded);
        Assert.False(UpdateCatalog.Parse([0x7B, 0xFF, 0x7D]).Succeeded);
        Assert.False(UpdateCatalog.Parse(Encoding.UTF8.GetBytes(new string('[', 10_000))).Succeeded);
    }
}
