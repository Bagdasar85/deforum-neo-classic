namespace NeoClassicManager.Core.Tests;

public sealed class VersionTests
{
    [Theory]
    [InlineData("1.039", "1.040")]
    [InlineData("1.999", "2.000")]
    [InlineData("9.999", "10.000")]
    [InlineData("0.999", "1.000")]
    public void NumericOrder(string older, string newer)
    {
        var (a, b) = (ProductVersion.Parse(older), ProductVersion.Parse(newer));

        Assert.True(a < b && b > a && a <= b && a != b);
        Assert.Equal(newer, b.ToString());
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("1")]
    [InlineData("1.39")]
    [InlineData("1.0390")]
    [InlineData(".039")]
    [InlineData("1.039 ")]
    [InlineData("1.039\n")]
    [InlineData("-1.039")]
    [InlineData("v1.039")]
    [InlineData("1.0.39")]
    [InlineData("1,039")]
    [InlineData("١.039")]
    [InlineData("9999999999.000")]
    [InlineData("99999999999999999999999999.000")]
    public void InvalidOrOversized(string? text) => Assert.False(ProductVersion.TryParse(text, out _));

    [Fact]
    public void ManagerVersionComesFromTheVersionFile()
    {
        var directory = new DirectoryInfo(AppContext.BaseDirectory);
        while (directory is not null && !File.Exists(Path.Combine(directory.FullName, "Directory.Build.props")))
            directory = directory.Parent;

        var expected = File.ReadAllText(Path.Combine(directory!.FullName, "VERSION")).Trim();

        Assert.Equal(expected, ManagerInfo.Version);
        Assert.True(ProductVersion.TryParse(expected, out _));
    }
}

public sealed class ReadOnlyTests : IDisposable
{
    private readonly TestTree _tree = new();
    public void Dispose() => _tree.Dispose();

    [Fact]
    public void InspectionChangesNothing()
    {
        var webUi = _tree.Forge();
        var release = TestTree.Release(webUi);
        File.Delete(Path.Combine(release, "style.css"));
        TestTree.Write(release, "extra.py", "#");
        TestTree.GitOrigin(TestTree.Upstream(webUi, "second"), "https://github.com/Tok/sd-forge-deforum");
        TestTree.Write(TestTree.Extension(webUi, "partial"), "scripts/deforum.py", "#");
        TestTree.Write(webUi, "config.json", "{}");
        _tree.Junction(TestTree.Extension(webUi, "junction"), _tree.Dir("target"));
        var before = _tree.Snapshot();

        InstallationInspector.Inspect(Path.GetDirectoryName(webUi)!);
        InstallationInspector.Inspect(webUi);
        InstallationInspector.Inspect(Path.Combine(_tree.Base, "missing"));

        Assert.Equal(before, _tree.Snapshot());
    }
}
