using System.Globalization;
using System.Reflection;

namespace NeoClassicManager.Core;

/// <summary>
/// An N.NNN product version (engine or Manager), compared as two integers.
/// "01.000" is accepted, as the engine manifest contract accepts it. The major part is limited to nine digits.
/// </summary>
public readonly record struct ProductVersion : IComparable<ProductVersion>
{
    private const int MaxMajorDigits = 9;
    private const int MinorDigits = 3;

    private ProductVersion(int major, int minor) => (Major, Minor) = (major, minor);

    public int Major { get; }
    public int Minor { get; }

    public static bool TryParse(string? text, out ProductVersion version)
    {
        version = default;
        if (text is null || text.Length > MaxMajorDigits + 1 + MinorDigits) return false;
        int dot = text.IndexOf('.');
        if (dot < 1 || dot > MaxMajorDigits || text.Length - dot - 1 != MinorDigits) return false;
        for (int i = 0; i < text.Length; i++)
            if (i != dot && !char.IsAsciiDigit(text[i])) return false;
        version = new ProductVersion(
            int.Parse(text.AsSpan(0, dot), CultureInfo.InvariantCulture),
            int.Parse(text.AsSpan(dot + 1), CultureInfo.InvariantCulture));
        return true;
    }

    public static ProductVersion Parse(string text) =>
        TryParse(text, out var version) ? version : throw new FormatException("Version is not in the N.NNN format.");

    public int CompareTo(ProductVersion other) =>
        Major != other.Major ? Major.CompareTo(other.Major) : Minor.CompareTo(other.Minor);

    public static bool operator <(ProductVersion left, ProductVersion right) => left.CompareTo(right) < 0;
    public static bool operator >(ProductVersion left, ProductVersion right) => left.CompareTo(right) > 0;
    public static bool operator <=(ProductVersion left, ProductVersion right) => left.CompareTo(right) <= 0;
    public static bool operator >=(ProductVersion left, ProductVersion right) => left.CompareTo(right) >= 0;

    public override string ToString() => string.Create(CultureInfo.InvariantCulture, $"{Major}.{Minor:000}");
}

public static class ManagerInfo
{
    /// <summary>The Manager's own version, taken from tools/manager/VERSION at build time.</summary>
    public static string Version { get; } =
        typeof(ManagerInfo).Assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion
        ?? "unknown";
}
