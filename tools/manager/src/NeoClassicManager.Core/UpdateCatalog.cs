using System.Text;
using System.Text.Json;

namespace NeoClassicManager.Core;

public sealed record EngineRelease(string Version, string ReleaseTag, string ManifestFileName);

public sealed record ManagerRelease(
    string Version, string MinimumSupportedVersion, string ReleaseTag, string DownloadFileName);

/// <summary>
/// The update catalog, schema 1. This mirrors parse_catalog in tools/release/validate_update_catalog.py, which
/// is the authority; Fixtures/catalog-contract.json checks that both give the same verdict.
/// A null product means no stable release of it, which is a normal state.
/// </summary>
public sealed record UpdateCatalog(EngineRelease? Engine, ManagerRelease? Manager)
{
    public const int SchemaVersion = 1;
    internal const int MaxSize = 64 * 1024;

    public static Result<UpdateCatalog> Parse(byte[] data)
    {
        try
        {
            return Result<UpdateCatalog>.Ok(Read(data));
        }
        catch (OperationFailedException e)
        {
            return Result<UpdateCatalog>.Failed(e.Failure);
        }
        catch (Exception e) when (e is JsonException or DecoderFallbackException or InvalidOperationException)
        {
            // InvalidOperationException: a string holding an unpaired surrogate escape.
            return Result<UpdateCatalog>.Failed(new(FailureKind.InvalidCatalog, e.Message));
        }
    }

    private static UpdateCatalog Read(byte[] data)
    {
        Require(data.Length <= MaxSize, "catalog exceeds the size limit");
        var text = new UTF8Encoding(false, throwOnInvalidBytes: true).GetString(data);
        Require(!text.StartsWith('﻿'), "catalog starts with a byte order mark");

        using var document = JsonDocument.Parse(text,
            new JsonDocumentOptions { AllowDuplicateProperties = false });
        var root = document.RootElement;
        Require(root.ValueKind == JsonValueKind.Object, "catalog must be a JSON object");

        Require(root.TryGetProperty("schema_version", out var schema) && schema.ValueKind == JsonValueKind.Number
            && schema.GetRawText().IndexOfAny(['.', 'e', 'E']) < 0, "schema_version must be an integer");
        if (schema.GetRawText() != "1")
            throw new OperationFailedException(FailureKind.UnsupportedCatalogSchema,
                "the catalog uses a schema this Manager does not know");
        CheckKeys(root, "catalog", "schema_version", "engine", "manager");

        EngineRelease? engine = null;
        if (Product(root, "engine", "latest_version", "release_tag", "manifest_filename") is { } e)
        {
            var version = Version(e, "latest_version");
            engine = new(version,
                Expect(e, "release_tag", ReleaseManifest.TagPrefix + version),
                Expect(e, "manifest_filename", $"{ReleaseManifest.ArtifactPrefix}-{version}.manifest.json"));
        }

        ManagerRelease? manager = null;
        if (Product(root, "manager",
            "latest_version", "minimum_supported_version", "release_tag", "download_filename") is { } m)
        {
            var version = Version(m, "latest_version");
            var minimum = Version(m, "minimum_supported_version");
            Require(ProductVersion.Parse(minimum) <= ProductVersion.Parse(version),
                "minimum_supported_version is newer than latest_version");
            manager = new(version, minimum,
                Expect(m, "release_tag", "manager-v" + version),
                Expect(m, "download_filename", $"Neo-Classic-Manager-{version}-win-x64.exe"));
        }
        return new(engine, manager);
    }

    /// <summary>Null when every field is null (no release); otherwise every field is a string.</summary>
    private static Dictionary<string, string>? Product(JsonElement root, string name, params string[] fields)
    {
        var product = root.GetProperty(name);
        CheckKeys(product, name, fields);
        if (fields.All(f => product.GetProperty(f).ValueKind == JsonValueKind.Null)) return null;
        Require(fields.All(f => product.GetProperty(f).ValueKind == JsonValueKind.String),
            $"{name}: fields must be all null or all strings");
        return fields.ToDictionary(f => f, f => product.GetProperty(f).GetString()!);
    }

    /// <summary>N.NNN without a leading zero, as the catalog requires (stricter than the manifest).</summary>
    private static string Version(Dictionary<string, string> product, string field)
    {
        var value = product[field];
        Require(ProductVersion.TryParse(value, out _) && (value[0] != '0' || value[1] == '.'),
            $"invalid {field}");
        return value;
    }

    private static string Expect(Dictionary<string, string> product, string field, string expected)
    {
        Require(product[field] == expected, $"{field} does not match the version");
        return expected;
    }

    private static void CheckKeys(JsonElement value, string where, params string[] expected)
    {
        Require(value.ValueKind == JsonValueKind.Object, $"{where} must be an object");
        var names = value.EnumerateObject().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
        Require(expected.All(names.Contains), $"{where} is missing a field");
        Require(names.Count == expected.Length, $"{where} has an unknown field");
    }

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new OperationFailedException(FailureKind.InvalidCatalog, message);
    }
}
