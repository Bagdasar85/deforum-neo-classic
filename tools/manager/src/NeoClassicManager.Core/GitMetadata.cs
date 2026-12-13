using System.Text;
using System.Text.RegularExpressions;

namespace NeoClassicManager.Core;

public sealed record GitRemote(string Name, string Url);

/// <summary>
/// Static reading of .git/config. Git is never executed, "include" directives and worktree pointers are never
/// followed. A remote URL is a hint about provenance, not proof of it.
/// </summary>
internal static class GitMetadata
{
    private const int MaxConfig = 64 * 1024;
    private const int MaxRemotes = 32;

    public static string? OriginOf(string repositoryRoot, List<Diagnostic> diagnostics)
    {
        var remotes = ReadRemotes(repositoryRoot, diagnostics);
        return remotes.FirstOrDefault(r => r.Name == "origin")?.Url;
    }

    /// <summary>Remote URLs with any embedded credentials removed.</summary>
    public static IReadOnlyList<GitRemote> ReadRemotes(string repositoryRoot, List<Diagnostic> diagnostics)
    {
        var gitPath = Path.Combine(repositoryRoot, ".git");
        switch (SafeFileSystem.Probe(gitPath))
        {
            case EntryKind.Missing:
                return [];
            case EntryKind.File:
            case EntryKind.ReparsePoint:
                diagnostics.Add(new(DiagnosticCode.GitPointerNotFollowed, DiagnosticSeverity.Info, gitPath));
                return [];
        }

        var status = SafeFileSystem.ReadBounded(repositoryRoot, ".git/config", MaxConfig, out var data);
        if (status == ReadStatus.Missing) return [];
        if (status != ReadStatus.Ok)
        {
            diagnostics.Add(new(DiagnosticCode.InvalidGitConfig, DiagnosticSeverity.Warning, gitPath,
                status.ToString()));
            return [];
        }
        return ParseRemotes(Encoding.UTF8.GetString(data));
    }

    internal static IReadOnlyList<GitRemote> ParseRemotes(string config)
    {
        var remotes = new List<GitRemote>();
        string? remote = null;
        foreach (var raw in config.TrimStart('\uFEFF').Split('\n'))
        {
            var line = raw.Trim();
            if (line.StartsWith('['))
            {
                var section = Regex.Match(line, """^\[\s*remote\s+"([^"\\]{1,100})"\s*\]""",
                    RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
                remote = section.Success ? section.Groups[1].Value : null;
                continue;
            }
            if (remote is null || remotes.Count >= MaxRemotes) continue;
            var entry = Regex.Match(line, """^url\s*=\s*(.+)$""",
                RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
            if (!entry.Success) continue;
            var value = entry.Groups[1].Value;
            int comment = Regex.Match(value, """\s[#;]""").Index;
            if (comment > 0) value = value[..comment];
            value = value.Trim().Trim('"');
            if (value.Length is > 0 and <= 500) remotes.Add(new(remote, Redact(value)));
        }
        return remotes;
    }

    /// <summary>Removes "user:token@" and query strings from URLs with a scheme.</summary>
    internal static string Redact(string url)
    {
        if (!url.Contains("://", StringComparison.Ordinal)) return url;
        url = Regex.Replace(url, "://[^/]*@", "://");
        int query = url.IndexOfAny(['?', '#']);
        return query < 0 ? url : url[..query];
    }

    /// <summary>"owner/repository" only for an exact github.com repository address.</summary>
    internal static string? GitHubRepository(string url)
    {
        const string name = "[A-Za-z0-9_.-]+";
        var match = Regex.Match(url,
            $@"\A(?:(?:https?|ssh|git)://(?:[^/@]*@)?github\.com/|git@github\.com:)({name})/({name}?)(?:\.git)?/?\z",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        if (!match.Success) return null;
        var owner = match.Groups[1].Value;
        var repository = match.Groups[2].Value;
        if (owner is "." or ".." || repository is "." or "..") return null;
        return $"{owner}/{repository}";
    }

    /// <summary>True for an address on some server, as opposed to a local directory.</summary>
    internal static bool IsNetworkRemote(string url) =>
        Regex.IsMatch(url, @"\A(?:(?:https?|ssh|git)://|[^/\\:]{2,}@[^/\\:]+:)", RegexOptions.IgnoreCase);
}
