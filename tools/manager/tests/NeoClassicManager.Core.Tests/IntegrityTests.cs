using System.Security.AccessControl;
using static NeoClassicManager.Core.InstallationInspector;

namespace NeoClassicManager.Core.Tests;

public sealed class IntegrityTests : IDisposable
{
    private readonly TestTree _tree = new();
    private readonly string _webUi;
    private readonly string _dir;

    public IntegrityTests()
    {
        _webUi = _tree.Forge();
        _dir = TestTree.Release(_webUi);
    }

    public void Dispose() => _tree.Dispose();

    private IntegrityReport Check() => Assert.Single(Inspect(_webUi).Candidates).Integrity;

    private string At(string relative) => Path.Combine(_dir, relative.Replace('/', '\\'));

    [Fact]
    public void AllManagedFilesMatch()
    {
        var report = Check();

        Assert.Equal(IntegrityState.MatchesLocalManifest, report.State);
        Assert.Equal(report.ManagedFiles, report.MatchingFiles);
        Assert.Empty(report.Findings);
        Assert.Empty(report.UnmanagedFiles);
        Assert.True(report.InventoryComplete);
    }

    [Fact]
    public void ModifiedSameSizeAndDifferentSize()
    {
        var bytes = File.ReadAllBytes(At("style.css"));
        bytes[0] ^= 1;
        File.WriteAllBytes(At("style.css"), bytes);
        File.AppendAllText(At("install.py"), "changed");

        var report = Check();

        Assert.Equal(IntegrityState.Modified, report.State);
        Assert.Equal(["install.py", "style.css"], report.Findings.Select(f => f.Path).Order(StringComparer.Ordinal));
        Assert.All(report.Findings, f => Assert.Equal(FileState.Modified, f.State));
    }

    [Fact]
    public void MissingFilesMakeItIncomplete()
    {
        File.Delete(At("docs/README.md"));
        File.AppendAllText(At("style.css"), "also changed");

        var report = Check();

        Assert.Equal(IntegrityState.Incomplete, report.State);
        Assert.Contains(new FileFinding("docs/README.md", FileState.Missing), report.Findings);
        Assert.Contains(new FileFinding("style.css", FileState.Modified), report.Findings);
    }

    [Fact]
    public void UnmanagedFilesAreListedButDoNotModify()
    {
        var commit = Assert.Single(Inspect(_webUi).Candidates).Release!.SourceCommit;
        TestTree.Write(_dir, "scripts/extra.py", "print()");
        TestTree.Write(_dir, "my preset.txt", "{}");
        TestTree.Write(_dir, "scripts/__pycache__/deforum.cpython-311.pyc", "x");
        TestTree.Write(_dir, "scripts/__pycache__/notes.txt", "x");
        TestTree.Write(_dir, "scripts/sourceless.pyc", "x");
        TestTree.Write(_dir, ".git/config", "");
        TestTree.DeployMetadata(_dir, commit);

        var report = Check();

        Assert.Equal(IntegrityState.MatchesLocalManifest, report.State);
        Assert.Equal(
            [".git/", "my preset.txt", "scripts/__pycache__/notes.txt", "scripts/extra.py", "scripts/sourceless.pyc"],
            report.UnmanagedFiles);
        Assert.Equal(1, report.CacheFiles);
        Assert.Equal([".deforum-deploy.json", ".deforum-release.json"],
            report.MetadataFiles.Order(StringComparer.Ordinal));
    }

    [Fact]
    public void UnreadableManagedFile()
    {
        using var denied = TestTree.Deny(At("style.css"), FileSystemRights.ReadData);

        var report = Check();

        Assert.Equal(IntegrityState.InspectionFailed, report.State);
        Assert.Contains(new FileFinding("style.css", FileState.Unreadable), report.Findings);
    }

    [Fact]
    public void RedirectedManagedDirectoryIsNotFollowed()
    {
        var copy = _tree.Dir("docs copy");
        TestTree.Write(copy, "README.md", TestTree.PackageFiles()["docs/README.md"]);
        Directory.Delete(At("docs"), recursive: true);
        _tree.Junction(At("docs"), copy);

        var inspection = Inspect(_webUi);

        var report = Assert.Single(inspection.Candidates).Integrity;
        Assert.Equal(IntegrityState.InspectionFailed, report.State);
        Assert.Contains(new FileFinding("docs/README.md", FileState.UnsafePath), report.Findings);
        Assert.False(inspection.ReadyForPlanning);
    }

    [Fact]
    public void InventoryLimitIsExplicit()
    {
        var inspection = Inspect(_webUi, new InspectionLimits { MaxInventoryEntries = 5 });

        var report = Assert.Single(inspection.Candidates).Integrity;
        Assert.False(report.InventoryComplete);
        Assert.Equal(IntegrityState.InspectionFailed, report.State);
        Assert.Equal(report.ManagedFiles, report.MatchingFiles); // managed files are checked independently
        Assert.False(inspection.ReadyForPlanning);
    }

    [Fact]
    public void CancelledInspection()
    {
        Assert.True(ReleaseManifest.TryParse(
            File.ReadAllBytes(At(".deforum-release.json")), out var manifest, out _));

        var report = IntegrityInspector.Inspect(_dir, manifest!, new(), new CancellationToken(canceled: true));

        Assert.True(report.Cancelled);
        Assert.False(report.InventoryComplete);
        Assert.Equal(IntegrityState.InspectionFailed, report.State);
    }

    [Fact]
    public void DifferentVersionFileIsReported()
    {
        File.WriteAllText(At("VERSION"), "1.040\n");

        var inspection = Inspect(_webUi);

        var candidate = Assert.Single(inspection.Candidates);
        Assert.Equal("1.039", candidate.Version);
        Assert.Equal(IntegrityState.Modified, candidate.Integrity.State);
        Assert.Contains(inspection.Diagnostics, d => d.Code == DiagnosticCode.VersionMismatch);
    }
}
