using System.Diagnostics;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;

// Junctions and access control lists: the tests, like the Manager itself, are for Windows.
[assembly: System.Runtime.Versioning.SupportedOSPlatform("windows")]

namespace NeoClassicManager.Core.Tests;

/// <summary>A simulated installation in a temporary directory with spaces and Cyrillic in its path.</summary>
internal sealed class TestTree : IDisposable
{
    private readonly List<string> _junctions = [];

    public TestTree()
    {
        Base = Path.Combine(Path.GetTempPath(), "ncm тест " + Guid.NewGuid().ToString("N")[..10]);
        Directory.CreateDirectory(Base);
    }

    public string Base { get; }

    public string Dir(string relative)
    {
        var path = Path.GetFullPath(Path.Combine(Base, relative));
        Directory.CreateDirectory(path);
        return path;
    }

    public static string Write(string root, string relative, string content)
    {
        var path = Path.Combine(root, relative.Replace('/', '\\'));
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllBytes(path, Encoding.UTF8.GetBytes(content));
        return path;
    }

    private static readonly string[] ForgeFiles =
    [
        "launch.py", "webui.py", "modules/extensions.py", "modules_forge/initialization.py",
        "modules_forge/forge_version.py", "backend/memory_management.py",
    ];

    /// <summary>Returns the WebUI root.</summary>
    public string Forge(string name = "Forge Neo портативный", bool portable = true, bool extensions = true)
    {
        var root = Dir(name);
        var webUi = portable ? Dir(Path.Combine(name, "webui")) : root;
        if (portable) Write(root, "run.bat", "@echo off\r\n");
        foreach (var file in ForgeFiles) Write(webUi, file, "# forge\n");
        Write(webUi, "modules_forge/forge_version.py", "version = \"neo\"\nrelease = \"2.34\"\n");
        if (extensions) Directory.CreateDirectory(Path.Combine(webUi, "extensions"));
        return webUi;
    }

    public static string Extension(string webUi, string name) => Path.Combine(webUi, "extensions", name);

    /// <summary>A Deforum with the structure of the Tok upstream: no VERSION, no metadata.</summary>
    public static string Upstream(string webUi, string name = "sd-forge-deforum")
    {
        var dir = Extension(webUi, name);
        Write(dir, "preload.py", "def preload(parser):\n    parser.add_argument(\n        \"--deforum-api\")\n");
        Write(dir, "scripts/deforum.py", "from scripts.deforum_extend_paths import deforum_sys_extend\n");
        Write(dir, "scripts/deforum_extend_paths.py", "def deforum_sys_extend(): pass\n");
        foreach (var module in new[] { "args", "render", "settings", "run_deforum" })
            Write(dir, $"scripts/deforum_helpers/{module}.py", "# module\n");
        return dir;
    }

    public static void GitOrigin(string repository, string url) => Write(repository, ".git/config",
        $"[core]\n\tbare = false\n[remote \"origin\"]\n\turl = {url}\n\tfetch = +refs/heads/*\n");

    public static void DeployMetadata(string dir, string sha, string? releaseTag = null) =>
        Write(dir, ".deforum-deploy.json", JsonSerializer.Serialize(new
        {
            sha,
            branch = "classic-baseline",
            deployedAt = "2026-12-01T10:00:00",
            tool = "tools/deployment/Deploy-Deforum.ps1",
            releaseTag,
        }));

    private static string Fixture(string name) =>
        File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Fixtures", name)).Replace("\r\n", "\n");

    public static string ManifestText() => Fixture("release-manifest.json");

    public static string ContractText() => Fixture("manifest-contract.json");

    public static Dictionary<string, string> PackageFiles() =>
        JsonSerializer.Deserialize<Dictionary<string, string>>(Fixture("release-tree.json"))!;

    /// <summary>The package built by the Python release tooling, installed with its manifest.</summary>
    public static string Release(string webUi, string name = "sd-forge-deforum")
    {
        var dir = Extension(webUi, name);
        foreach (var (path, content) in PackageFiles()) Write(dir, path, content);
        Write(dir, ".deforum-release.json", ManifestText());
        return dir;
    }

    public string Junction(string link, string target)
    {
        var start = new ProcessStartInfo("cmd.exe") { UseShellExecute = false, RedirectStandardOutput = true };
        foreach (var argument in new[] { "/c", "mklink", "/J", link, target }) start.ArgumentList.Add(argument);
        using var process = Process.Start(start)!;
        process.WaitForExit();
        Assert.Equal(0, process.ExitCode);
        _junctions.Add(link);
        return link;
    }

    /// <summary>Denies the current user a right on a file or directory until the result is disposed.</summary>
    public static IDisposable Deny(string path, FileSystemRights rights)
    {
        var rule = new FileSystemAccessRule(WindowsIdentity.GetCurrent().User!, rights, AccessControlType.Deny);
        if (Directory.Exists(path))
        {
            var info = new DirectoryInfo(path);
            var security = info.GetAccessControl();
            security.AddAccessRule(rule);
            info.SetAccessControl(security);
            return new Restore(() => { security.RemoveAccessRule(rule); info.SetAccessControl(security); });
        }
        else
        {
            var info = new FileInfo(path);
            var security = info.GetAccessControl();
            security.AddAccessRule(rule);
            info.SetAccessControl(security);
            return new Restore(() => { security.RemoveAccessRule(rule); info.SetAccessControl(security); });
        }
    }

    private sealed class Restore(Action action) : IDisposable
    {
        public void Dispose() => action();
    }

    /// <summary>Every object below the base with its attributes, write time and content hash.</summary>
    public List<string> Snapshot(string? root = null)
    {
        var result = new List<string>();
        var pending = new Stack<DirectoryInfo>([new DirectoryInfo(root ?? Base)]);
        while (pending.Count > 0)
        {
            foreach (var entry in pending.Pop().EnumerateFileSystemInfos())
            {
                // Asked of the object itself: the time NTFS shows in a parent listing is updated lazily, so it can
                // change when a directory is merely opened.
                var written = File.GetLastWriteTimeUtc(entry.FullName);
                var line = $"{entry.FullName}|{entry.Attributes}|{written.Ticks}";
                if (entry is FileInfo file)
                    line += "|" + Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(file.FullName)));
                else if ((entry.Attributes & FileAttributes.ReparsePoint) == 0)
                    pending.Push((DirectoryInfo)entry);
                result.Add(line);
            }
        }
        result.Sort(StringComparer.Ordinal);
        return result;
    }

    public void Dispose()
    {
        foreach (var junction in _junctions)
            if (Directory.Exists(junction)) Directory.Delete(junction); // the link only, never its target
        Directory.Delete(Base, recursive: true);
    }
}
