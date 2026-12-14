using System.Text;
using System.Text.RegularExpressions;

namespace NeoClassicManager.Core;

public enum ForgeLayout { None, PortableWrapper, DirectWebUi }

/// <summary>What the directory structure looks like. It says nothing about runtime compatibility.</summary>
public enum ForgeStructure { NotRecognized, GenericWebUi, Partial, Uncertain, Recognized }

/// <summary>No Forge configuration has a recorded test result yet, so there is no "compatible" value.</summary>
public enum Compatibility { NotApplicable, Untested, UnsupportedNetworkPath }

public sealed record ForgeInfo(
    string SelectedPath,
    ForgeLayout Layout,
    ForgeStructure Structure,
    Compatibility Compatibility,
    string? WebUiRoot,
    string? WrapperRoot,
    string? ExtensionsDirectory,
    string? VersionHint,
    string? ReleaseHint,
    string? OriginHint);

internal static class ForgeDiscovery
{
    private const string LaunchScript = "launch.py";
    private const string WebUiScript = "webui.py";
    private const string ExtensionsModule = "modules/extensions.py";

    /// <summary>Present in Forge but not in AUTOMATIC1111.</summary>
    private static readonly string[] ForgeMarkers =
    [
        "modules_forge/initialization.py",
        "modules_forge/forge_version.py",
        "backend/memory_management.py",
    ];

    private const int MaxVersionFile = 16 * 1024;

    public static ForgeInfo Discover(string selected, bool network, List<Diagnostic> diagnostics)
    {
        var portableRoot = Path.Combine(selected, "webui");
        var portableKind = SafeFileSystem.Probe(portableRoot);
        var direct = Classify(selected);
        var portable = portableKind switch
        {
            EntryKind.Directory => Classify(portableRoot),
            EntryKind.Missing or EntryKind.File => ForgeStructure.NotRecognized,
            _ => ForgeStructure.Uncertain,
        };
        if (SafeFileSystem.IsUncertain(portableKind))
        {
            diagnostics.Add(new(portableKind == EntryKind.ReparsePoint
                ? DiagnosticCode.RedirectedPath : DiagnosticCode.PathAccessDenied,
                DiagnosticSeverity.Blocking, portableRoot));
        }

        bool usePortable = portable != ForgeStructure.NotRecognized && portable >= direct;
        var structure = usePortable ? portable : direct;
        if (direct == ForgeStructure.Recognized && portable == ForgeStructure.Recognized)
            diagnostics.Add(new(DiagnosticCode.AmbiguousForgeLayout, DiagnosticSeverity.Blocking, selected));

        if (structure == ForgeStructure.NotRecognized)
        {
            diagnostics.Add(new(DiagnosticCode.ForgeNotRecognized, DiagnosticSeverity.Blocking, selected));
            return new(selected, ForgeLayout.None, structure, Compatibility.NotApplicable,
                null, null, null, null, null, null);
        }

        var webUi = usePortable ? portableRoot : selected;
        var webUiUsable = !usePortable || portableKind == EntryKind.Directory;
        var wrapper = usePortable ? selected : FindWrapper(selected);

        if (structure != ForgeStructure.Recognized)
        {
            var code = structure switch
            {
                ForgeStructure.GenericWebUi => DiagnosticCode.GenericWebUi,
                ForgeStructure.Partial => DiagnosticCode.ForgePartialStructure,
                _ => DiagnosticCode.PathUnreadable,
            };
            diagnostics.Add(new(code, DiagnosticSeverity.Blocking, webUi));
        }

        string? version = null, release = null, origin = null;
        if (webUiUsable)
        {
            if (SafeFileSystem.ReadBounded(webUi, "modules_forge/forge_version.py", MaxVersionFile, out var data)
                == ReadStatus.Ok)
            {
                var text = Encoding.UTF8.GetString(data);
                version = Assignment(text, "version");
                release = Assignment(text, "release");
            }
            origin = GitMetadata.OriginOf(webUi, diagnostics);
            if (origin is null && wrapper is not null) origin = GitMetadata.OriginOf(wrapper, diagnostics);
        }

        var compatibility = network ? Compatibility.UnsupportedNetworkPath
            : structure == ForgeStructure.Recognized ? Compatibility.Untested
            : Compatibility.NotApplicable;

        return new(selected, usePortable ? ForgeLayout.PortableWrapper : ForgeLayout.DirectWebUi, structure,
            compatibility, webUiUsable ? webUi : null, wrapper,
            webUiUsable ? Path.Combine(webUi, "extensions") : null, version, release, origin);
    }

    private static ForgeStructure Classify(string root)
    {
        bool uncertain = false;
        bool IsFile(string relative)
        {
            var kind = SafeFileSystem.ProbeBelow(root, relative, out _);
            uncertain |= SafeFileSystem.IsUncertain(kind);
            return kind == EntryKind.File;
        }

        bool launch = IsFile(LaunchScript);
        bool webUi = IsFile(WebUiScript);
        bool extensions = IsFile(ExtensionsModule);
        int forge = ForgeMarkers.Count(IsFile);

        if (uncertain) return ForgeStructure.Uncertain;
        if (launch && webUi && extensions && forge >= 2) return ForgeStructure.Recognized;
        if (forge >= 1 && (launch || webUi)) return ForgeStructure.Partial;
        if (launch && (webUi || extensions)) return ForgeStructure.GenericWebUi;
        return ForgeStructure.NotRecognized;
    }

    /// <summary>The portable wrapper is only claimed when its own launcher files are next to "webui".</summary>
    internal static string? FindWrapper(string webUi)
    {
        if (!string.Equals(Path.GetFileName(webUi), "webui", StringComparison.OrdinalIgnoreCase)) return null;
        var parent = Path.GetDirectoryName(webUi);
        if (parent is null) return null;
        return new[] { "run.bat", "environment.bat" }
            .Any(name => SafeFileSystem.Probe(Path.Combine(parent, name)) == EntryKind.File) ? parent : null;
    }

    private static string? Assignment(string text, string name)
    {
        var match = Regex.Match(text, "^" + name + """\s*=\s*["']([A-Za-z0-9._+ -]{1,40})["']""",
            RegexOptions.Multiline | RegexOptions.CultureInvariant);
        return match.Success ? match.Groups[1].Value : null;
    }
}
