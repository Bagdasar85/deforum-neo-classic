using System.Text;
using System.Text.Json;

namespace NeoClassicManager.Core.Tests;

public sealed class ManifestTests
{
    private sealed record Case(string name, string old, string @new, bool valid);

    private static List<Case> Cases() => JsonSerializer.Deserialize<List<Case>>(TestTree.ContractText())!;

    public static TheoryData<string> CaseNames() => new(Cases().Select(c => c.name));

    /// <summary>The expected verdicts come from tools/release/verify_release.py.</summary>
    [Theory]
    [MemberData(nameof(CaseNames))]
    public void SameVerdictAsPythonVerifier(string name)
    {
        var c = Cases().Single(x => x.name == name);
        var text = TestTree.ManifestText();
        if (c.name == "trailing data") text += "{}";
        else if (c.old.Length == 0) text = c.@new + text;
        else
        {
            int at = text.IndexOf(c.old, StringComparison.Ordinal);
            Assert.True(at >= 0, "mutation does not apply");
            text = text[..at] + c.@new + text[(at + c.old.Length)..];
        }

        bool valid = ReleaseManifest.TryParse(Encoding.UTF8.GetBytes(text), out var manifest, out var error);

        Assert.True(valid == c.valid, $"{name}: expected valid={c.valid}, error: {error}");
        Assert.Equal(valid, manifest is not null);
    }

    [Fact]
    public void ParsesGeneratedManifest()
    {
        Assert.True(ReleaseManifest.TryParse(
            Encoding.UTF8.GetBytes(TestTree.ManifestText()), out var manifest, out _));

        Assert.Equal("1.039", manifest!.Version);
        Assert.Equal(TestTree.PackageFiles().Count, manifest.Files.Count);
        Assert.Equal("Deforum-Neo-Classic-1.039.zip", manifest.ArchiveFileName);
    }

    [Theory]
    [InlineData("")]
    [InlineData("null")]
    [InlineData("[]")]
    [InlineData("{}")]
    [InlineData("{\"schema_version\": 1}")]
    [InlineData("{\"schema_version\": 1, \"product\": \"\\ud800\"}")]
    public void GarbageIsRejectedWithoutThrowing(string text) =>
        Assert.False(ReleaseManifest.TryParse(Encoding.UTF8.GetBytes(text), out _, out _));

    [Fact]
    public void InvalidUtf8DeepNestingAndOversizeAreRejected()
    {
        Assert.False(ReleaseManifest.TryParse([0x7B, 0xFF, 0x7D], out _, out _));
        Assert.False(ReleaseManifest.TryParse(Encoding.ASCII.GetBytes(new string('[', 100_000)), out _, out _));
        Assert.False(ReleaseManifest.TryParse(new byte[ReleaseManifest.MaxManifestSize + 1], out _, out _));
    }
}
