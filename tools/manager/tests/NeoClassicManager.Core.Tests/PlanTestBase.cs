using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace NeoClassicManager.Core.Tests;

/// <summary>Simulated installations and prepared packages for the planning tests.</summary>
public abstract class PlanTestBase : IDisposable
{
    internal const string Manager = "1.003";
    internal const string Target = "1.039";
    private const string ManifestFileName = ".deforum-release.json";

    private protected readonly TestTree _tree = new();
    private readonly FakeGitHub _github = new();
    private readonly List<PreparedPackage> _packages = [];
    private readonly string _work;

    protected PlanTestBase() => _work = _tree.Dir("work");

    public void Dispose()
    {
        foreach (var package in _packages) package.Dispose();
        _tree.Dispose();
        GC.SuppressFinalize(this);
    }

    /// <summary>The files of the package under test, as the archive holds them.</summary>
    internal static Dictionary<string, byte[]> PackageFiles()
    {
        using var zip = new ZipArchive(new MemoryStream(Contract.Archive));
        return zip.Entries.ToDictionary(e => e.FullName, e =>
        {
            using var stream = e.Open();
            using var copy = new MemoryStream();
            stream.CopyTo(copy);
            return copy.ToArray();
        }, StringComparer.Ordinal);
    }

    private PackageService Service() => new(new GitHubTransport(_github), Manager, _work);

    internal PreparedPackage Local(string? manifest = null)
    {
        var (archive, manifestPath) = Contract.Write(_tree.Dir("files"), manifest: manifest);
        var result = Service().PrepareLocal(archive, manifestPath);
        Assert.True(result.Succeeded, result.Failure?.Detail);
        _packages.Add(result.Value!);
        return result.Value!;
    }

    internal PreparedPackage Official()
    {
        _github.PublishEngine();
        var result = Service().PrepareStableAsync().GetAwaiter().GetResult();
        Assert.True(result.Succeeded, result.Failure?.Detail);
        _packages.Add(result.Value!);
        return result.Value!;
    }

    internal static PlanEnvironment Environment(
        Func<FileSystemFacts, FileSystemFacts?>? change = null, string manager = Manager) =>
        new(manager, directory => FileSystemFacts.Query(directory) is { } facts
            ? change is null ? facts : change(facts) : null);

    internal InstallationPlan Plan(
        string path, PreparedPackage? package = null, PlanOptions? options = null, PlanEnvironment? environment = null,
        CancellationToken token = default) =>
        InstallationPlanner.Plan(path, package ?? Official(), options ?? new(), environment ?? Environment(), token);

    internal static string Write(string root, string relative, byte[] content)
    {
        var path = Path.Combine(root, relative.Replace('/', '\\'));
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllBytes(path, content);
        return path;
    }

    internal static byte[] Bytes(string text) => Encoding.UTF8.GetBytes(text);

    internal static string Manifest(string version, IReadOnlyDictionary<string, byte[]> files) =>
        JsonSerializer.Serialize(new
        {
            schema_version = 1,
            product = "deforum-neo-classic",
            version,
            channel = "stable",
            source_commit = new string('a', 40),
            release_tag = "engine-v" + version,
            minimum_manager_version = "1.001",
            installation = new { directory_name = "sd-forge-deforum" },
            archive = new
            {
                filename = $"Deforum-Neo-Classic-{version}.zip",
                sha256 = new string('b', 64),
                size_bytes = 1000,
            },
            compatibility = new { target = "Forge Neo", tested_configurations = Array.Empty<object>() },
            files = files.OrderBy(f => f.Key, StringComparer.Ordinal).Select(f => new
            {
                path = f.Key,
                size_bytes = f.Value.Length,
                sha256 = Convert.ToHexStringLower(SHA256.HashData(f.Value)),
            }),
        });

    /// <summary>An installed release with its manifest.</summary>
    /// <param name="change">What that release shipped differently from the package under test.</param>
    internal static string Installed(
        string webUi, string version = Target, string name = "sd-forge-deforum",
        Action<Dictionary<string, byte[]>>? change = null)
    {
        var files = PackageFiles();
        if (version != Target) files["VERSION"] = Bytes(version + "\n");
        change?.Invoke(files);
        var directory = TestTree.Extension(webUi, name);
        foreach (var (path, content) in files) Write(directory, path, content);
        Write(directory, ManifestFileName, Bytes(Manifest(version, files)));
        return directory;
    }

    /// <summary>A development deployment: Neo Classic files and no manifest.</summary>
    internal static string Development(string webUi, string? version = Target, string name = "sd-forge-deforum")
    {
        var directory = TestTree.Extension(webUi, name);
        foreach (var (path, content) in PackageFiles())
            if (path != "VERSION") Write(directory, path, content);
        if (version is not null) Write(directory, "VERSION", Bytes(version + "\n"));
        TestTree.DeployMetadata(directory, new string('a', 40));
        return directory;
    }

    /// <summary>A file CPython could have written.</summary>
    internal static byte[] Compiled() => [0x0d, 0x0a, 0x0d, 0x0a, .. new byte[28]];

    internal static void Blocked(InstallationPlan plan, DiagnosticCode code)
    {
        Assert.Equal(PlanOperation.Blocked, plan.Operation);
        Assert.Contains(plan.Diagnostics, d => d.Code == code && d.Severity == DiagnosticSeverity.Blocking);
    }

    internal static void Planned(InstallationPlan plan, PlanOperation operation)
    {
        Assert.True(plan.Operation == operation, $"{plan.Operation}: "
            + string.Join("; ", plan.Diagnostics.Select(d => $"{d.Severity} {d.Code} {d.Path} {d.Detail}")));
        Assert.DoesNotContain(plan.Diagnostics, d => d.Severity == DiagnosticSeverity.Blocking);
    }

    internal static PlannedItem Item(InstallationPlan plan, string path) =>
        Assert.Single(plan.Items, i => i.Path == path && i.Class != ItemClass.ManagedNew);
}
