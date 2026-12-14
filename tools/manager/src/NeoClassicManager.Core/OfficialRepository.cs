namespace NeoClassicManager.Core;

/// <summary>
/// The only addresses the Manager builds. Nothing downloaded from the network (catalog, manifest or API
/// response) supplies a URL; versions, tags and file names are validated before they are put into one.
/// </summary>
public static class OfficialRepository
{
    public const string Name = "Bagdasar85/deforum-neo-classic";

    public static Uri Catalog { get; } =
        new($"https://raw.githubusercontent.com/{Name}/classic-baseline/tools/release/update.json");

    /// <summary>For a person to open in a browser; the Manager does not request it.</summary>
    public static Uri ReleasesPage { get; } = new($"https://github.com/{Name}/releases");

    public static Uri Download(string tag, string fileName) =>
        new($"https://github.com/{Name}/releases/download/{tag}/{fileName}");

    internal static Uri Api(string path) => new($"https://api.github.com/repos/{Name}/{path}");
}
