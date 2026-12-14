namespace NeoClassicManager.Core.Tests;

/// <summary>Work folders, volumes, storage and the promise to change nothing.</summary>
public sealed class PlanSafetyTests : PlanTestBase
{
    [Fact]
    public void WrapperAndWebUiGiveTheSameContext()
    {
        var webUi = _tree.Forge("Forge с пробелами и юникод 漢");
        var wrapper = Path.GetDirectoryName(webUi)!;
        Installed(webUi);
        var package = Official();

        var fromWrapper = Plan(wrapper, package);
        var fromWebUi = Plan(webUi, package);
        var otherCase = Plan(webUi.ToUpperInvariant() + "\\", package);

        foreach (var plan in new[] { fromWebUi, otherCase })
        {
            Planned(plan, PlanOperation.Reinstall);
            Assert.Equal(fromWrapper.Paths!.DataRoot, plan.Paths!.DataRoot);
            Assert.Equal(fromWrapper.Paths.CanonicalTarget, plan.Paths.CanonicalTarget);
            Assert.Equal(fromWrapper.Existing!.FileSystemId, plan.Existing!.FileSystemId);
        }
        Assert.Equal(Path.Combine(wrapper, "NeoClassicManager"), fromWrapper.Paths!.DataRoot);
    }

    [Fact]
    public void WithoutLauncherFilesBothSelectionsStillAgree()
    {
        var webUi = _tree.Forge();
        var wrapper = Path.GetDirectoryName(webUi)!;
        File.Delete(Path.Combine(wrapper, "run.bat"));
        var package = Official();

        var fromWrapper = Plan(wrapper, package);
        var fromWebUi = Plan(webUi, package);

        Assert.Equal(Path.Combine(webUi, "NeoClassicManager"), fromWrapper.Paths!.DataRoot);
        Assert.Equal(fromWrapper.Paths.DataRoot, fromWebUi.Paths!.DataRoot);
    }

    [Fact]
    public void DirectWebUiKeepsItsDataInside()
    {
        var webUi = _tree.Forge("plain forge", portable: false);

        var plan = Plan(webUi);

        Planned(plan, PlanOperation.Install);
        Assert.Equal(Path.Combine(webUi, "NeoClassicManager"), plan.Paths!.DataRoot);
    }

    [Theory]
    [InlineData("selected")]
    [InlineData("ancestor")]
    [InlineData("extensions")]
    [InlineData("data root")]
    public void RedirectedPlacesBlock(string what)
    {
        var webUi = _tree.Forge(extensions: what != "extensions");
        var wrapper = Path.GetDirectoryName(webUi)!;
        var target = _tree.Dir("target");
        var path = webUi;
        var code = DiagnosticCode.RedirectedPath;
        switch (what)
        {
            case "selected": path = _tree.Junction(Path.Combine(_tree.Base, "link"), wrapper); break;
            case "ancestor":
                path = Path.Combine(_tree.Junction(Path.Combine(_tree.Base, "link"), _tree.Base),
                    Path.GetRelativePath(_tree.Base, webUi));
                break;
            case "extensions": _tree.Junction(Path.Combine(webUi, "extensions"), target); break;
            case "data root":
                _tree.Junction(Path.Combine(wrapper, "NeoClassicManager"), target);
                code = DiagnosticCode.DataRootUnsafe;
                break;
        }

        Blocked(Plan(path), code);
    }

    [Theory]
    [InlineData("empty", null)]
    [InlineData("empty skeleton", null)]
    [InlineData("file", DiagnosticCode.DataRootUnsafe)]
    [InlineData("stranger's file", DiagnosticCode.DataRootOccupied)]
    [InlineData("stranger's folder", DiagnosticCode.DataRootOccupied)]
    [InlineData("backup present", DiagnosticCode.DataRootOccupied)]
    [InlineData("staging left", DiagnosticCode.RecoveryStatePresent)]
    [InlineData("recovery left", DiagnosticCode.RecoveryStatePresent)]
    [InlineData("junction child", DiagnosticCode.DataRootUnsafe)]
    public void ExistingDataRootIsNotAssumedToBeOurs(string what, DiagnosticCode? code)
    {
        var webUi = _tree.Forge();
        Installed(webUi);
        var data = Path.Combine(Path.GetDirectoryName(webUi)!, "NeoClassicManager");
        if (what != "file") Directory.CreateDirectory(data);
        switch (what)
        {
            case "file": File.WriteAllText(data, "x"); break;
            case "empty skeleton":
                foreach (var name in new[] { "backups", "staging", "recovery", "logs", "preserved-user-files" })
                    Directory.CreateDirectory(Path.Combine(data, name));
                break;
            case "stranger's file": TestTree.Write(data, "notes.txt", "x"); break;
            case "stranger's folder": Directory.CreateDirectory(Path.Combine(data, "photos")); break;
            case "backup present": TestTree.Write(data, "backups/old/file", "x"); break;
            case "staging left": TestTree.Write(data, "staging/abc/file", "x"); break;
            case "recovery left": Directory.CreateDirectory(Path.Combine(data, "recovery", "abc")); break;
            case "junction child": _tree.Junction(Path.Combine(data, "backups"), _tree.Dir("target")); break;
        }
        var wrapper = Path.GetDirectoryName(webUi)!;
        var before = _tree.Snapshot(wrapper);

        var plan = Plan(webUi);

        if (code is null) Planned(plan, PlanOperation.Reinstall);
        else Blocked(plan, code.Value);
        Assert.Equal(before, _tree.Snapshot(wrapper));
    }

    [Theory]
    [InlineData("network", DiagnosticCode.NetworkPath)]
    [InlineData("fat32", DiagnosticCode.UnsupportedFileSystem)]
    [InlineData("optical", DiagnosticCode.UnsupportedFileSystem)]
    [InlineData("unknown", DiagnosticCode.FileSystemUncertain)]
    [InlineData("other volume", DiagnosticCode.DifferentVolume)]
    [InlineData("no free space", DiagnosticCode.InsufficientSpace)]
    [InlineData("free space unknown", DiagnosticCode.FreeSpaceUnknown)]
    public void UnsuitableVolumesBlock(string what, DiagnosticCode code)
    {
        var webUi = _tree.Forge();
        Installed(webUi);
        var environment = Environment(facts => what switch
        {
            "network" => facts with { DriveType = DriveType.Network },
            "fat32" => facts with { FileSystem = "FAT32" },
            "optical" => facts with { DriveType = DriveType.CDRom },
            "unknown" => null,
            "other volume" => facts.FinalPath.EndsWith("extensions")
                ? facts with { VolumeSerial = facts.VolumeSerial + 1 } : facts,
            "no free space" => facts with { AvailableBytes = 1024 },
            _ => facts with { AvailableBytes = null },
        });

        var plan = Plan(webUi, environment: environment);

        Blocked(plan, code);
        if (what == "no free space") Assert.Equal(StorageStatus.Insufficient, plan.Storage.Status);
        if (what == "free space unknown") Assert.Equal(StorageStatus.FreeSpaceUnknown, plan.Storage.Status);
    }

    [Fact]
    public void RealVolumeFactsAreReported()
    {
        var facts = FileSystemFacts.Query(_tree.Base)!;

        Assert.Equal("NTFS", facts.FileSystem);
        Assert.Equal(DriveType.Fixed, facts.DriveType);
        Assert.True(facts.AvailableBytes > 0);
        Assert.True(facts.ClusterBytes >= 512);
        Assert.Equal(facts.VolumeSerial, FileSystemFacts.Query(_tree.Dir("child"))!.VolumeSerial);
        Assert.NotEqual(facts.FileId, FileSystemFacts.Query(_tree.Dir("child"))!.FileId);
        Assert.Null(FileSystemFacts.Query(Path.Combine(_tree.Base, "missing")));
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void LargeUserDataIsCountedOnceAndOnlyWhereCopied(bool fullBackup)
    {
        var webUi = _tree.Forge();
        var directory = Installed(webUi);
        const long large = 200L * 1024 * 1024; // beyond every package limit
        using (var file = File.Create(Path.Combine(directory, "model.bin"))) file.SetLength(large);

        var plan = Plan(webUi, options: new() { FullBackup = fullBackup });

        Planned(plan, PlanOperation.Reinstall);
        var storage = plan.Storage;
        Assert.True(storage.ExistingBytes > large);
        Assert.Equal(fullBackup ? storage.ExistingBytes : large, storage.FullBytes + storage.SelectiveBytes);
        var written = storage.NewReleaseBytes + storage.FullBytes + storage.SelectiveBytes + storage.OverheadBytes;
        Assert.Equal(written + storage.SafetyMarginBytes, storage.RequiredAdditionalBytes);
        // The rename that keeps the old directory recoverable is not a second copy of it.
        Assert.True(storage.RequiredAdditionalBytes < 2 * large);
    }

    [Fact]
    public void AbsurdSizesNeverWrapAround()
    {
        var huge = new InventoryEntry("a", ItemKind.File, long.MaxValue - 10, null, FileAttributes.Normal);

        var estimate = StorageEstimator.Estimate(
            [new("x", 100, "")], 100, [huge, huge], [], PermanentCopy.FullSnapshot, 4096, long.MaxValue);

        Assert.Equal(StorageStatus.Unreliable, estimate.Status);
        Assert.Equal(long.MaxValue, estimate.RequiredAdditionalBytes);
        Assert.Equal(long.MaxValue, PreservationPlanner.Sum([long.MaxValue, 1]));
    }

    [Fact]
    public void EstimateRoundsUpToClustersAndKeepsAMargin()
    {
        var files = new ManifestFile[] { new("a/b.py", 1, ""), new("c.py", 1, "") };

        var small = StorageEstimator.Estimate(files, 0, [], [], PermanentCopy.None, 4096, long.MaxValue);
        var large = StorageEstimator.Estimate(files, 0, [], [], PermanentCopy.None, 65536, long.MaxValue);

        Assert.True(large.OverheadBytes - small.OverheadBytes >= 3 * (65536 - 4096));
        Assert.Equal(128L * 1024 * 1024, small.SafetyMarginBytes);
        Assert.Equal(StorageStatus.Sufficient, small.Status);
        Assert.Equal(0, small.ExistingBytes);
    }

    [Fact]
    public void PlanningChangesNothing()
    {
        var webUi = _tree.Forge();
        var wrapper = Path.GetDirectoryName(webUi)!;
        var directory = Installed(webUi, "1.038");
        TestTree.Write(directory, "scripts/default_settings.txt", "mine");
        TestTree.Write(directory, "scripts/user.py", "raise SystemExit('executed')");
        TestTree.Write(directory, "install.py", "open('executed', 'w')");
        Directory.CreateDirectory(Path.Combine(directory, "empty"));
        TestTree.Write(webUi, "config.json", "{}");
        var official = Official();
        var local = Local();
        var before = _tree.Snapshot(wrapper);

        foreach (var package in new[] { official, local })
        foreach (var fullBackup in new[] { true, false })
        foreach (var path in new[] { wrapper, webUi })
            Planned(Plan(path, package, new() { FullBackup = fullBackup }), PlanOperation.Update);

        Assert.Equal(before, _tree.Snapshot(wrapper));
        Assert.False(Directory.Exists(Path.Combine(wrapper, "NeoClassicManager")));
    }

    [Theory]
    [InlineData(1)]
    [InlineData(4)]
    public void CancellationLeavesNoPartialPlan(int atQuery)
    {
        var webUi = _tree.Forge();
        Installed(webUi);
        using var cancel = new CancellationTokenSource();
        int queries = 0;
        // Query 1 comes before discovery, query 4 just before the inventory.
        var environment = Environment(facts =>
        {
            if (++queries == atQuery) cancel.Cancel();
            return facts;
        });

        var plan = Plan(webUi, environment: environment, token: cancel.Token);

        Blocked(plan, DiagnosticCode.Cancelled);
        Assert.Empty(plan.Items);
        Assert.Null(plan.InventoryDigest);
        Assert.Null(plan.Paths);
    }

    [Fact]
    public void CancellationStopsTheInventoryItself()
    {
        var directory = _tree.Dir("x");
        TestTree.Write(directory, "a", "a");
        using var cancel = new CancellationTokenSource();
        cancel.Cancel();

        Assert.Throws<OperationCanceledException>(
            () => InstallationInventory.Take(directory, new(), cancel.Token));
    }
}
