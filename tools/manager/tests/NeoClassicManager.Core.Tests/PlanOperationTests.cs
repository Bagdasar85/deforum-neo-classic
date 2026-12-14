namespace NeoClassicManager.Core.Tests;

/// <summary>Which operation is chosen, and which packages may be planned with.</summary>
public sealed class PlanOperationTests : PlanTestBase
{
    [Fact]
    public void FirstInstallation()
    {
        var webUi = _tree.Forge();
        var wrapper = Path.GetDirectoryName(webUi)!;
        var package = Official();

        var plan = Plan(wrapper, package);

        Planned(plan, PlanOperation.Install);
        Assert.Equal(PlanEligibility.Production, plan.Eligibility);
        Assert.Null(plan.Existing);
        Assert.Empty(plan.Items);
        Assert.False(plan.Preservation.TemporaryRollbackRequired);
        Assert.False(plan.Preservation.MandatoryPreservationRequired);
        Assert.Equal(PermanentCopy.None, plan.Preservation.Copy);
        var paths = plan.Paths!;
        Assert.Equal(Path.Combine(wrapper, "NeoClassicManager"), paths.DataRoot);
        Assert.Equal(Path.Combine(webUi, "extensions", "sd-forge-deforum"), paths.CanonicalTarget);
        Assert.Equal(package.ContentDirectory, paths.PackageContent);
        Assert.Equal((null, null, null, null),
            (paths.ExistingExtension, paths.FullBackup, paths.SelectivePreservation, paths.Recovery));
        Assert.Equal(StorageStatus.Sufficient, plan.Storage.Status);
        Assert.Equal(PackageFiles().Values.Sum(f => (long)f.Length), plan.Storage.NewReleaseBytes);
        Assert.Contains(ExecutionCheck.ForgeStopped, plan.RequiredChecks);
        Assert.DoesNotContain(ExecutionCheck.ProductionPackage, plan.RequiredChecks);
        Assert.DoesNotContain(ExecutionCheck.ReverifyInventory, plan.RequiredChecks);
        Assert.Equal(package.ManifestSha256, plan.Package.ManifestSha256);
        Assert.False(Directory.Exists(paths.DataRoot));
    }

    [Theory]
    [InlineData("1.038", PlanOperation.Update)]
    [InlineData("1.039", PlanOperation.Reinstall)]
    public void NeoClassicReleaseIsUpdatedOrReinstalled(string installed, PlanOperation expected)
    {
        var webUi = _tree.Forge();
        var directory = Installed(webUi, installed);

        var plan = Plan(webUi);

        Planned(plan, expected);
        Assert.Equal((directory, "sd-forge-deforum", DeforumIdentity.NeoClassicRelease, installed),
            (plan.Existing!.Path, plan.Existing.DirectoryName, plan.Existing.Identity, plan.Existing.Version));
        Assert.NotNull(plan.Existing.FileSystemId);
        Assert.NotNull(plan.InventoryDigest);
        Assert.False(plan.Preservation.CompletePreservationMandatory);
        Assert.Contains(ExecutionCheck.ReverifyInventory, plan.RequiredChecks);
    }

    [Fact]
    public void DamagedInstallationOfTheSameVersionIsReinstalled()
    {
        var webUi = _tree.Forge();
        var directory = Installed(webUi);
        File.Delete(Path.Combine(directory, @"scripts\deforum_helpers\render.py"));
        TestTree.Write(directory, "style.css", "changed");

        var plan = Plan(webUi);

        Planned(plan, PlanOperation.Reinstall);
        Assert.Contains(plan.Diagnostics, d => d.Code == DiagnosticCode.InstallationModified);
        Assert.Equal((1, 1), (plan.Summary.ManagedToRestore, plan.Summary.ModifiedToPreserve));
    }

    [Theory]
    [InlineData("1.039", PlanOperation.Reinstall)]
    [InlineData("1.001", PlanOperation.Update)]
    public void DevelopmentDeploymentIsComparedButPreservedCompletely(string version, PlanOperation expected)
    {
        var webUi = _tree.Forge();
        Development(webUi, version);

        var plan = Plan(webUi, options: new() { FullBackup = false });

        Planned(plan, expected);
        Assert.Equal(MandatoryReason.NoPreviousManifest, plan.Preservation.Reason);
        Assert.Equal(PermanentCopy.FullSnapshot, plan.Preservation.Copy);
    }

    [Theory]
    [InlineData("upstream")]
    [InlineData("fork")]
    [InlineData("no origin")]
    [InlineData("probable")]
    [InlineData("neo without VERSION")]
    public void OtherInstallationsAreReplaced(string kind)
    {
        var webUi = _tree.Forge();
        var directory = kind == "neo without VERSION"
            ? Development(webUi, version: null, name: "my deforum")
            : TestTree.Upstream(webUi, "my deforum");
        if (kind == "upstream") TestTree.GitOrigin(directory, "https://github.com/Tok/sd-forge-deforum");
        if (kind == "fork") TestTree.GitOrigin(directory, "https://user:secret@example.com/someone/deforum.git");
        if (kind == "probable")
        {
            // A newer number in a mere likelihood is not a proven downgrade.
            TestTree.Write(directory, "VERSION", "9.000\n");
            TestTree.Write(directory, "scripts/deforum_helpers/ui_overview.py", "#");
        }

        var plan = Plan(webUi);

        Planned(plan, PlanOperation.Replace);
        Assert.Equal("my deforum", plan.Paths!.OriginalDirectoryName);
        Assert.Equal(Path.Combine(webUi, "extensions", "sd-forge-deforum"), plan.Paths.CanonicalTarget);
        Assert.True(plan.Preservation.CompletePreservationMandatory);
        Assert.Equal(PermanentCopy.FullSnapshot, plan.Preservation.Copy);
        Assert.Equal(kind is "probable" or "neo without VERSION",
            plan.Diagnostics.Any(d => d.Code == DiagnosticCode.VersionUncertain));
        Assert.DoesNotContain("secret", System.Text.Json.JsonSerializer.Serialize(plan));
    }

    [Theory]
    [InlineData("release")]
    [InlineData("development")]
    [InlineData("edited VERSION")]
    public void ThereIsNoAutomaticDowngrade(string kind)
    {
        var webUi = _tree.Forge();
        if (kind == "release") Installed(webUi, "1.040");
        else if (kind == "development") Development(webUi, "1.040");
        else TestTree.Write(Installed(webUi), "VERSION", "1.040\n");

        var plan = Plan(webUi);

        Blocked(plan, DiagnosticCode.DowngradeBlocked);
        Assert.Null(plan.Paths);
    }

    [Fact]
    public void ContradictoryVersionIsNotCalledAnUpdate()
    {
        var webUi = _tree.Forge();
        TestTree.Write(Installed(webUi), "VERSION", "1.001\n");

        var plan = Plan(webUi);

        Planned(plan, PlanOperation.Replace);
        Assert.Equal(MandatoryReason.ContradictoryMetadata, plan.Preservation.Reason);
    }

    [Theory]
    [InlineData("conflicting", DiagnosticCode.ProvenanceConflict)]
    [InlineData("two", DiagnosticCode.MultipleDeforumCandidates)]
    [InlineData("unrelated target", DiagnosticCode.CanonicalTargetUnrelated)]
    [InlineData("target is a file", DiagnosticCode.CanonicalTargetUnrelated)]
    [InlineData("partial", DiagnosticCode.PartialDeforumMatch)]
    [InlineData("no extensions", DiagnosticCode.ExtensionsDirectoryMissing)]
    [InlineData("not forge", DiagnosticCode.ForgeNotRecognized)]
    [InlineData("missing", DiagnosticCode.PathNotFound)]
    public void UnclearSituationsAreBlocked(string what, DiagnosticCode code)
    {
        var webUi = _tree.Forge(extensions: what != "no extensions");
        var path = webUi;
        switch (what)
        {
            case "conflicting":
                var dir = TestTree.Upstream(webUi);
                TestTree.GitOrigin(dir, "https://github.com/Tok/sd-forge-deforum");
                TestTree.DeployMetadata(dir, new string('a', 40));
                break;
            case "two":
                Installed(webUi);
                TestTree.Upstream(webUi, "second");
                break;
            case "unrelated target":
                TestTree.Upstream(webUi, "elsewhere");
                TestTree.Write(TestTree.Extension(webUi, "sd-forge-deforum"), "other.py", "#");
                break;
            case "target is a file": TestTree.Write(webUi, "extensions/sd-forge-deforum", "x"); break;
            case "partial": TestTree.Write(TestTree.Extension(webUi, "half"), "scripts/deforum.py", "#"); break;
            case "not forge": path = _tree.Dir("plain"); break;
            case "missing": path = Path.Combine(_tree.Base, "nowhere"); break;
        }

        var plan = Plan(path);

        Blocked(plan, code);
        Assert.Null(plan.Paths);
        Assert.Equal(StorageStatus.NotEstimated, plan.Storage.Status);
    }

    [Fact]
    public void LocalPackagePlanIsForDevelopmentOnly()
    {
        var webUi = _tree.Forge();

        var plan = Plan(webUi, Local());

        Planned(plan, PlanOperation.Install);
        Assert.Equal(PlanEligibility.DevelopmentOnly, plan.Eligibility);
        Assert.Contains(ExecutionCheck.ProductionPackage, plan.RequiredChecks);
        Assert.Contains(plan.Diagnostics, d => d.Code == DiagnosticCode.DevelopmentOnlyPackage);
    }

    [Fact]
    public void PublicEntryPointUsesTheBuiltManagerVersion()
    {
        var webUi = _tree.Forge();

        var plan = InstallationPlanner.Plan(webUi, Official());

        Assert.Equal(ManagerInfo.Version, plan.ManagerVersion);
        Planned(plan, PlanOperation.Install);
    }

    [Fact]
    public void ManagerTooOldForThePackage()
    {
        var webUi = _tree.Forge();

        var plan = Plan(webUi, environment: Environment(manager: "1.000"));

        Blocked(plan, DiagnosticCode.ManagerTooOld);
        Assert.Equal(PlanEligibility.NotEligible, plan.Eligibility);
    }

    [Theory]
    [InlineData("changed file", DiagnosticCode.PackageChanged)]
    [InlineData("missing file", DiagnosticCode.PackageChanged)]
    [InlineData("extra file", DiagnosticCode.PackageChanged)]
    [InlineData("extra folder", DiagnosticCode.PackageChanged)]
    [InlineData("junction", DiagnosticCode.PackageChanged)]
    [InlineData("redirected content", DiagnosticCode.PackageUnavailable)]
    [InlineData("changed manifest", DiagnosticCode.PackageChanged)]
    [InlineData("missing manifest", DiagnosticCode.PackageChanged)]
    [InlineData("consumed", DiagnosticCode.PackageUnavailable)]
    [InlineData("disposed", DiagnosticCode.PackageUnavailable)]
    [InlineData("kept", DiagnosticCode.PackageUnavailable)]
    public void AlteredOrUnavailablePackageIsRefused(string what, DiagnosticCode code)
    {
        var webUi = _tree.Forge();
        var package = Official();
        var content = package.ContentDirectory;
        var outside = _tree.Dir("outside");
        switch (what)
        {
            case "changed file": TestTree.Write(content, "install.py", "changed"); break;
            case "missing file": File.Delete(Path.Combine(content, "install.py")); break;
            case "extra file": TestTree.Write(content, "scripts/extra.py", "#"); break;
            case "extra folder": Directory.CreateDirectory(Path.Combine(content, "scripts", "empty")); break;
            case "junction": _tree.Junction(Path.Combine(content, "scripts", "link"), outside); break;
            case "redirected content":
                var moved = Path.Combine(outside, "content");
                Directory.Move(content, moved);
                _tree.Junction(content, moved);
                break;
            case "changed manifest": File.AppendAllText(package.ManifestPath, " "); break;
            case "missing manifest": File.Delete(package.ManifestPath); break;
            case "consumed": Directory.Move(content, Path.Combine(outside, "content")); break;
            case "disposed": package.Dispose(); break;
            case "kept": package.Keep(); break;
        }

        var plan = Plan(webUi, package);

        Blocked(plan, code);
        Assert.Equal(PlanEligibility.NotEligible, plan.Eligibility);
    }
}
