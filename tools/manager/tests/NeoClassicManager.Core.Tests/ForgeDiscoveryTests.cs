using System.Security.AccessControl;
using static NeoClassicManager.Core.InstallationInspector;

namespace NeoClassicManager.Core.Tests;

public sealed class ForgeDiscoveryTests : IDisposable
{
    private readonly TestTree _tree = new();
    public void Dispose() => _tree.Dispose();

    private static bool Has(InspectionReport report, DiagnosticCode code) =>
        report.Diagnostics.Any(d => d.Code == code);

    [Fact]
    public void PortableWrapper()
    {
        var webUi = _tree.Forge();
        var wrapper = Path.GetDirectoryName(webUi)!;

        var report = Inspect(wrapper);

        Assert.Equal(InspectionOutcome.Completed, report.Outcome);
        Assert.Equal(ForgeLayout.PortableWrapper, report.Forge!.Layout);
        Assert.Equal(ForgeStructure.Recognized, report.Forge.Structure);
        Assert.Equal(Compatibility.Untested, report.Forge.Compatibility);
        Assert.Equal(webUi, report.Forge.WebUiRoot);
        Assert.Equal(wrapper, report.Forge.WrapperRoot);
        Assert.Equal(("neo", "2.34"), (report.Forge.VersionHint, report.Forge.ReleaseHint));
        Assert.Equal(DeforumState.NotDetected, report.Deforum);
        Assert.Equal(CanonicalTargetState.Absent, report.CanonicalTarget!.State);
        Assert.True(report.ReadyForPlanning);
    }

    [Fact]
    public void WebUiDirectorySelectedDirectly()
    {
        var webUi = _tree.Forge();

        var report = Inspect(webUi);

        Assert.Equal(ForgeLayout.DirectWebUi, report.Forge!.Layout);
        Assert.Equal(webUi, report.Forge.WebUiRoot);
        Assert.Equal(Path.GetDirectoryName(webUi), report.Forge.WrapperRoot);
        Assert.True(report.ReadyForPlanning);
    }

    [Fact]
    public void StandaloneWebUiHasNoWrapper()
    {
        var report = Inspect(_tree.Forge("plain forge", portable: false));

        Assert.Equal(ForgeLayout.DirectWebUi, report.Forge!.Layout);
        Assert.Null(report.Forge.WrapperRoot);
    }

    [Fact]
    public void RelativeInputTrailingSeparatorAndCaseAreNormalized()
    {
        var webUi = _tree.Forge("Forge", portable: false);
        var relative = Path.GetRelativePath(Environment.CurrentDirectory, webUi);

        Assert.Equal(webUi, Inspect(relative + "\\").Forge!.WebUiRoot);
        Assert.Equal(ForgeStructure.Recognized, Inspect(webUi.ToUpperInvariant()).Forge!.Structure);
    }

    [Fact]
    public void GenericWebUiIsNotForge()
    {
        var root = _tree.Dir("a1111");
        foreach (var file in new[] { "launch.py", "webui.py", "modules/extensions.py" })
            TestTree.Write(root, file, "#\n");
        TestTree.Upstream(root);

        var report = Inspect(root);

        Assert.Equal(ForgeStructure.GenericWebUi, report.Forge!.Structure);
        Assert.Equal(Compatibility.NotApplicable, report.Forge.Compatibility);
        Assert.True(Has(report, DiagnosticCode.GenericWebUi));
        Assert.Single(report.Candidates); // still reported
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void LaunchAndExtensionsAloneAreNotForge()
    {
        var root = _tree.Dir("something");
        TestTree.Write(root, "launch.py", "#\n");
        _tree.Dir("something\\extensions");

        Assert.NotEqual(ForgeStructure.Recognized, Inspect(root).Forge!.Structure);
    }

    [Fact]
    public void UnrelatedDirectoryIsNotScanned()
    {
        var root = _tree.Dir("documents");
        TestTree.Upstream(root);

        var report = Inspect(root);

        Assert.Equal(ForgeLayout.None, report.Forge!.Layout);
        Assert.Equal(DeforumState.NotInspected, report.Deforum);
        Assert.Empty(report.Candidates);
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void MissingExtensionsDirectoryIsNotCreated()
    {
        var webUi = _tree.Forge(extensions: false);

        var report = Inspect(webUi);

        Assert.True(Has(report, DiagnosticCode.ExtensionsDirectoryMissing));
        Assert.Equal(DeforumState.NotDetected, report.Deforum);
        Assert.False(Directory.Exists(Path.Combine(webUi, "extensions")));
    }

    [Fact]
    public void FileWhereExtensionsShouldBe()
    {
        var webUi = _tree.Forge(extensions: false);
        TestTree.Write(webUi, "extensions", "not a directory");

        var report = Inspect(webUi);

        Assert.True(Has(report, DiagnosticCode.ExtensionsPathNotDirectory));
        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.False(report.ReadyForPlanning);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData("C:\\bad|name")]
    [InlineData("C:\\folder\\file:stream")]
    [InlineData("\\\\?\\C:\\Windows")]
    [InlineData("\\\\.\\PhysicalDrive0")]
    public void UnusableInput(string? input)
    {
        var report = Inspect(input!);

        Assert.Equal(InspectionOutcome.InvalidInput, report.Outcome);
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void MissingDirectoryFileAndTooLongPath()
    {
        var file = TestTree.Write(_tree.Base, "a file.txt", "x");

        Assert.True(Has(Inspect(Path.Combine(_tree.Base, "nope")), DiagnosticCode.PathNotFound));
        Assert.True(Has(Inspect(file), DiagnosticCode.PathNotDirectory));
        var tooLong = Inspect(Path.Combine(_tree.Base, new string('a', 300)));
        Assert.Equal(InspectionOutcome.InvalidInput, tooLong.Outcome);
    }

    [Fact]
    public void JunctionAsSelectedDirectoryOrAncestorIsNotFollowed()
    {
        _tree.Forge("real");
        var link = _tree.Junction(Path.Combine(_tree.Base, "link"), Path.Combine(_tree.Base, "real"));

        foreach (var selected in new[] { link, Path.Combine(link, "webui") })
        {
            var report = Inspect(selected);

            Assert.Equal(InspectionOutcome.Failed, report.Outcome);
            Assert.True(Has(report, DiagnosticCode.RedirectedPath));
            Assert.Null(report.Forge);
        }
    }

    [Fact]
    public void JunctionedWebUiIsNotFollowed()
    {
        var real = _tree.Forge("real", portable: false);
        TestTree.Upstream(real);
        var wrapper = _tree.Dir("wrapper");
        _tree.Junction(Path.Combine(wrapper, "webui"), real);

        var report = Inspect(wrapper);

        Assert.Equal(ForgeStructure.Uncertain, report.Forge!.Structure);
        Assert.Null(report.Forge.WebUiRoot);
        Assert.Empty(report.Candidates);
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void JunctionedExtensionsDirectoryIsNotFollowed()
    {
        var real = _tree.Forge("real", portable: false);
        TestTree.Upstream(real);
        var webUi = _tree.Forge("other", portable: false, extensions: false);
        _tree.Junction(Path.Combine(webUi, "extensions"), Path.Combine(real, "extensions"));

        var report = Inspect(webUi);

        Assert.True(Has(report, DiagnosticCode.RedirectedPath));
        Assert.Empty(report.Candidates);
        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.Equal(CanonicalTargetState.Uncertain, report.CanonicalTarget!.State);
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void AccessDeniedIsUncertaintyNotAbsence()
    {
        var webUi = _tree.Forge(portable: false);
        TestTree.Upstream(webUi);
        using var denied = TestTree.Deny(Path.Combine(webUi, "extensions"), FileSystemRights.ListDirectory);

        var report = Inspect(webUi);

        Assert.True(Has(report, DiagnosticCode.PathAccessDenied));
        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void CancellationIsReportedAsFailure()
    {
        var webUi = _tree.Forge();

        var report = Inspect(webUi, token: new CancellationToken(canceled: true));

        Assert.Equal(InspectionOutcome.Failed, report.Outcome);
        Assert.True(Has(report, DiagnosticCode.Cancelled));
        Assert.False(report.ReadyForPlanning);
    }
}
