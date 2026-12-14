using System.Security.AccessControl;

namespace NeoClassicManager.Core.Tests;

/// <summary>What becomes of each existing object, and what is kept permanently.</summary>
public sealed class PlanPreservationTests : PlanTestBase
{
    private const string Settings = "scripts/default_settings.txt";
    private const string Overview = "scripts/deforum_helpers/ui_overview.py";
    private const string Render = "scripts/deforum_helpers/render.py";

    /// <summary>An older release with one of everything done to it.</summary>
    private static string Lived(string webUi)
    {
        var directory = Installed(webUi, "1.038", change: files =>
        {
            files["scripts/retired.py"] = Bytes("retired\n");
            files["scripts/retired_edited.py"] = Bytes("retired too\n");
            files.Remove(Overview); // new in the release under test
        });
        // The package's overview module is not in the old manifest: this one is the user's own.
        TestTree.Write(directory, Overview, "user file with a managed name");
        TestTree.Write(directory, "scripts/retired_edited.py", "edited");
        TestTree.Write(directory, "style.css", "edited");
        TestTree.Write(directory, Settings, "my settings");
        File.Delete(Path.Combine(directory, Render.Replace('/', '\\')));

        TestTree.Write(directory, "models/my model.safetensors", "weights");
        TestTree.Write(directory, "presets/мой пресет.txt", "preset");
        TestTree.Write(directory, "scripts/user_hook.py", "#");
        Directory.CreateDirectory(Path.Combine(directory, "empty", "deeper"));
        File.SetAttributes(TestTree.Write(directory, "hidden.cfg", "h"), FileAttributes.Hidden);
        TestTree.Write(directory, ".git/config", "[core]\n");
        TestTree.Write(directory, ".git/objects/ab/cdef", "object");

        Write(directory, "scripts/__pycache__/deforum.cpython-313.pyc", Compiled());
        TestTree.Write(directory, "scripts/deforum_helpers/__pycache__/notes.txt", "not a cache");
        TestTree.Write(directory, "scripts/deforum_helpers/__pycache__/fake.cpython-313.pyc", "no magic here at all");
        Write(directory, "scripts/deforum_helpers/__pycache__/args.cpython-313.opt-2.pyc", Compiled());
        Write(directory, "scripts/standalone.cpython-313.pyc", Compiled());
        return directory;
    }

    [Fact]
    public void EveryObjectGetsItsDisposition()
    {
        var webUi = _tree.Forge();
        Lived(webUi);

        var plan = Plan(webUi);

        Planned(plan, PlanOperation.Update);
        void Is(string path, ItemClass @class, ItemDisposition disposition)
        {
            var item = Item(plan, path);
            Assert.Equal((path, @class, disposition), (path, item.Class, item.Disposition));
        }

        Is("install.py", ItemClass.ManagedUnchanged, ItemDisposition.ReplaceWithRelease);
        Is("style.css", ItemClass.ManagedModified, ItemDisposition.PreserveSeparately);
        Is(Settings, ItemClass.ManagedModified, ItemDisposition.PreserveSeparately);
        Is(Render, ItemClass.ManagedMissing, ItemDisposition.RestoreFromRelease);
        Is("scripts/retired.py", ItemClass.ManagedObsolete, ItemDisposition.RetireFromActive);
        Is("scripts/retired_edited.py", ItemClass.ManagedModified, ItemDisposition.PreserveSeparately);
        Assert.False(Item(plan, "scripts/retired_edited.py").InNewRelease);
        Is(Overview, ItemClass.Unmanaged, ItemDisposition.PreserveSeparately);
        Assert.True(Item(plan, Overview).InNewRelease);
        Assert.Contains(plan.Items, i => i.Path == Overview && i.Class == ItemClass.ManagedNew
            && i.Disposition == ItemDisposition.AddFromRelease);
        foreach (var path in new[]
        {
            "models/my model.safetensors", "presets/мой пресет.txt", "scripts/user_hook.py", "hidden.cfg",
            ".git/config", ".git/objects/ab/cdef", "scripts/deforum_helpers/__pycache__/notes.txt",
            "scripts/deforum_helpers/__pycache__/fake.cpython-313.pyc", "scripts/standalone.cpython-313.pyc",
        })
            Is(path, ItemClass.Unmanaged, ItemDisposition.PreserveSeparately);
        foreach (var path in new[] { "models", "presets", ".git", "empty", "empty/deeper",
            "scripts/deforum_helpers/__pycache__" })
            Is(path, ItemClass.UnmanagedDirectory, ItemDisposition.PreserveSeparately);
        Is("scripts", ItemClass.ManagedDirectory, ItemDisposition.NoAction);
        Is("scripts/__pycache__", ItemClass.PythonCache, ItemDisposition.OmitFromPreservation);
        Is("scripts/__pycache__/deforum.cpython-313.pyc", ItemClass.PythonCache, ItemDisposition.OmitFromPreservation);
        Is("scripts/deforum_helpers/__pycache__/args.cpython-313.opt-2.pyc",
            ItemClass.PythonCache, ItemDisposition.OmitFromPreservation);
        Is(".deforum-release.json", ItemClass.InstallationMetadata, ItemDisposition.ReplaceMetadata);

        Assert.All(plan.Items.Where(i => i.Kind == ItemKind.File && i.Class != ItemClass.ManagedNew),
            i => Assert.Equal(64, i.Sha256!.Length));
        var summary = plan.Summary;
        Assert.Equal(2, summary.ObsoleteManaged);
        Assert.Equal(1, summary.ManagedToRestore);
        Assert.Equal(1, summary.ManagedToAdd);
        Assert.Equal(3, summary.ModifiedToPreserve); // style.css, settings, edited retired file
        Assert.Equal(10, summary.AdditionalToPreserve);
        Assert.True(summary.DefaultSettingsPreserved);
        Assert.Contains(plan.Diagnostics, d => d.Code == DiagnosticCode.SettingsPreserved);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void OptionalFullBackupNeverDropsMandatoryPreservation(bool fullBackup)
    {
        var webUi = _tree.Forge();
        var directory = Lived(webUi);

        var plan = Plan(webUi, options: new() { FullBackup = fullBackup });

        var policy = plan.Preservation;
        var selected = plan.Items.Where(i => i.Disposition == ItemDisposition.PreserveSeparately).ToList();
        var everything = Directory.EnumerateFiles(directory, "*", new EnumerationOptions
        {
            RecurseSubdirectories = true,
            AttributesToSkip = 0,
        }).Sum(f => new FileInfo(f).Length);
        Assert.Equal(fullBackup, policy.FullBackupRequested);
        Assert.True(policy.TemporaryRollbackRequired);
        Assert.True(policy.MandatoryPreservationRequired);
        Assert.False(policy.CompletePreservationMandatory);
        Assert.Equal(selected.Count(i => i.Kind == ItemKind.File), policy.SelectiveFiles);
        Assert.Equal(selected.Sum(i => i.SizeBytes ?? 0), policy.SelectiveBytes);
        Assert.Equal(fullBackup, policy.FullRestoreAvailable);
        Assert.Equal(fullBackup ? PermanentCopy.FullSnapshot : PermanentCopy.SelectiveFiles, policy.Copy);
        Assert.Equal(fullBackup ? everything : policy.SelectiveBytes, policy.PermanentBytes);
        // Never two copies of the same thing.
        Assert.Equal(fullBackup, plan.Paths!.FullBackup is not null);
        Assert.Equal(!fullBackup, plan.Paths.SelectivePreservation is not null);
        Assert.Equal(fullBackup ? everything : 0, plan.Storage.FullBytes);
        Assert.Equal(fullBackup ? 0 : policy.SelectiveBytes, plan.Storage.SelectiveBytes);
        Assert.NotNull(plan.Paths.Recovery);
    }

    [Fact]
    public void CleanInstallationWithoutFullBackupKeepsNothingPermanently()
    {
        var webUi = _tree.Forge();
        Installed(webUi);

        var plan = Plan(webUi, options: new() { FullBackup = false });

        Planned(plan, PlanOperation.Reinstall);
        Assert.False(plan.Preservation.MandatoryPreservationRequired);
        Assert.True(plan.Preservation.TemporaryRollbackRequired);
        Assert.Equal(0, plan.Preservation.PermanentBytes);
        Assert.Equal((null, null), (plan.Paths!.FullBackup, plan.Paths.SelectivePreservation));
    }

    [Theory]
    [InlineData("upstream", MandatoryReason.NoPreviousManifest)]
    [InlineData("broken manifest", MandatoryReason.InvalidPreviousManifest)]
    public void WithoutABaselineEverythingIsPreserved(string what, MandatoryReason reason)
    {
        var webUi = _tree.Forge();
        var directory = what == "upstream" ? TestTree.Upstream(webUi) : Development(webUi);
        if (what == "broken manifest") TestTree.Write(directory, ".deforum-release.json", "{}");
        Write(directory, "scripts/__pycache__/deforum.cpython-313.pyc", Compiled());
        TestTree.Write(directory, ".git/config", "[core]\n");
        Directory.CreateDirectory(Path.Combine(directory, "empty"));

        var plan = Plan(webUi, options: new() { FullBackup = false });

        Assert.Equal(reason, plan.Preservation.Reason);
        Assert.True(plan.Preservation.CompletePreservationMandatory);
        Assert.False(plan.Preservation.FullBackupRequested);
        Assert.Equal(PermanentCopy.FullSnapshot, plan.Preservation.Copy);
        Assert.True(plan.Preservation.FullRestoreAvailable);
        Assert.All(plan.Items, i => Assert.Equal(ItemDisposition.PreserveInSnapshot, i.Disposition));
        Assert.Equal(ItemClass.PythonCache, Item(plan, "scripts/__pycache__/deforum.cpython-313.pyc").Class);
        Assert.Contains(plan.Items, i => i.Path == ".git/config");
        Assert.Contains(plan.Items, i => i.Path == "empty" && i.Kind == ItemKind.Directory);
        Assert.Null(plan.Paths!.SelectivePreservation);
        Assert.NotNull(plan.Paths.FullBackup);
    }

    [Fact]
    public void FilesAndFoldersThatTradePlacesAreBothPreserved()
    {
        var webUi = _tree.Forge();
        var directory = Installed(webUi);
        File.Delete(Path.Combine(directory, "style.css"));
        TestTree.Write(directory, "style.css/inside.txt", "a folder now");

        var plan = Plan(webUi);

        Planned(plan, PlanOperation.Reinstall);
        Assert.Contains(plan.Items, i => i.Path == "style.css" && i.Class == ItemClass.UnmanagedDirectory);
        Assert.Contains(plan.Items, i => i.Path == "style.css" && i.Class == ItemClass.ManagedMissing);
        Assert.Equal(ItemDisposition.PreserveSeparately, Item(plan, "style.css/inside.txt").Disposition);
    }

    [Theory]
    [InlineData("junction")]
    [InlineData("junction in .git")]
    [InlineData("unreadable file")]
    [InlineData("unreadable folder")]
    [InlineData("entry limit")]
    [InlineData("depth limit")]
    public void IncompleteOrUnsafeInventoryBlocks(string what)
    {
        var webUi = _tree.Forge();
        var directory = TestTree.Upstream(webUi);
        TestTree.Write(directory, "data/big.bin", "x");
        TestTree.Write(directory, ".git/config", "[core]\n");
        var outside = _tree.Dir("outside");
        TestTree.Write(outside, "secret.txt", "s");
        var limits = new InventoryLimits();
        IDisposable? denied = null;
        var expected = DiagnosticCode.ExtensionUnreadable;
        switch (what)
        {
            case "junction":
                _tree.Junction(Path.Combine(directory, "data", "link"), outside);
                expected = DiagnosticCode.ExtensionRedirected;
                break;
            case "junction in .git":
                _tree.Junction(Path.Combine(directory, ".git", "link"), outside);
                expected = DiagnosticCode.ExtensionRedirected;
                break;
            case "unreadable file":
                denied = TestTree.Deny(Path.Combine(directory, "data", "big.bin"), FileSystemRights.ReadData);
                break;
            case "unreadable folder":
                denied = TestTree.Deny(Path.Combine(directory, "data"), FileSystemRights.ListDirectory);
                break;
            case "entry limit":
                limits = new() { MaxEntries = 5 };
                expected = DiagnosticCode.InventoryIncomplete;
                break;
            case "depth limit":
                limits = new() { MaxDepth = 1 };
                Directory.CreateDirectory(Path.Combine(directory, "data", "a", "b"));
                expected = DiagnosticCode.InventoryIncomplete;
                break;
        }

        InstallationPlan plan;
        using (denied) plan = Plan(webUi, options: new() { Inventory = limits });

        Blocked(plan, expected);
        Assert.Null(plan.InventoryDigest);
        Assert.DoesNotContain(plan.Items, i => i.Path.Contains("secret.txt"));
        Assert.NotEqual(StorageStatus.Sufficient, plan.Storage.Status);
    }

    [Fact]
    public void RedirectionAndCaseCollisionsAreProblemsOfTheEntry()
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        InventoryProblem Of(string name, FileAttributes attributes = FileAttributes.Normal) =>
            InstallationInventory.Problem(name, "d/" + name, attributes, seen);

        Assert.Equal(InventoryProblem.None, Of("Model.bin"));
        // Possible only in a case-sensitive folder, which needs elevation to create.
        Assert.Equal(InventoryProblem.NameCollision, Of("model.BIN"));
        // A file symbolic link also needs elevation to create.
        Assert.Equal(InventoryProblem.Redirected, Of("link.py", FileAttributes.ReparsePoint));
        foreach (var name in new[] { "trailing.", "trailing ", "NUL", "com1.txt" })
            Assert.Equal(InventoryProblem.AmbiguousName, Of(name));
    }

    [Fact]
    public void DigestFollowsTheContent()
    {
        var webUi = _tree.Forge();
        var directory = Installed(webUi);
        var package = Official();

        var first = Plan(webUi, package).InventoryDigest;
        var again = Plan(webUi, package).InventoryDigest;
        TestTree.Write(directory, "added.txt", "a");
        var changed = Plan(webUi, package).InventoryDigest;

        Assert.Equal(first, again);
        Assert.NotEqual(first, changed);
    }
}
