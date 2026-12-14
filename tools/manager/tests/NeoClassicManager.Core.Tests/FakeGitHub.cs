using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NeoClassicManager.Core.Tests;

/// <summary>The package of the shared archive contract: built by the Python release builder.</summary>
internal static class Contract
{


    private static readonly JsonDocument Document = JsonDocument.Parse(
        File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Fixtures", "archive-contract.json")));

    public static byte[] Archive => Document.RootElement.GetProperty("archive").GetBytesFromBase64();

    public static string Manifest => Document.RootElement.GetProperty("manifest").GetString()!;

    public const string FileName = "Deforum-Neo-Classic-1.039.zip";

    public static IEnumerable<JsonElement> Cases => Document.RootElement.GetProperty("cases").EnumerateArray();

    public static byte[] Apply(byte[] data, JsonElement edits)
    {
        var result = new MemoryStream();
        int position = 0;
        foreach (var edit in edits.EnumerateArray())
        {
            int offset = edit[0].GetInt32(), length = edit[1].GetInt32();
            result.Write(data, position, offset - position);
            result.Write(edit[2].GetBytesFromBase64());
            position = offset + length;
        }
        result.Write(data, position, data.Length - position);
        return result.ToArray();
    }

    /// <summary>The same package labelled as a stable release.</summary>
    public static string StableManifest(params (string Old, string New)[] changes)
    {
        var text = Manifest.Replace("\"channel\": \"test\"", "\"channel\": \"stable\"");
        foreach (var (old, @new) in changes)
        {
            Assert.Contains(old, text);
            text = text.Replace(old, @new);
        }
        return text;
    }

    public static (string Archive, string Manifest) Write(string directory, byte[]? archive = null, string? manifest = null)
    {
        var archivePath = Path.Combine(directory, FileName);
        var manifestPath = Path.Combine(directory, "Deforum-Neo-Classic-1.039.manifest.json");
        File.WriteAllBytes(archivePath, archive ?? Archive);
        File.WriteAllText(manifestPath, manifest ?? Manifest);
        return (archivePath, manifestPath);
    }
}

/// <summary>A progress sink that runs on the reporting thread, so tests can interfere at an exact moment.</summary>
internal sealed class Hook(Action<OperationProgress>? action = null) : IProgress<OperationProgress>
{
    public List<OperationProgress> Seen { get; } = [];

    public void Report(OperationProgress value)
    {
        Seen.Add(value);
        action?.Invoke(value);
    }
}

/// <summary>A response body that hands out its data and then never ends, or breaks.</summary>
internal sealed class StalledStream(byte[] data, Exception? failure = null) : Stream
{
    private int _at;

    public override async ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken token = default)
    {
        if (_at < data.Length)
        {
            int n = Math.Min(buffer.Length, data.Length - _at);
            data.AsMemory(_at, n).CopyTo(buffer);
            _at += n;
            return n;
        }
        if (failure is not null) throw failure;
        await Task.Delay(Timeout.Infinite, token);
        return 0;
    }

    public override int Read(byte[] buffer, int offset, int count) => throw new NotSupportedException();
    public override bool CanRead => true;
    public override bool CanSeek => false;
    public override bool CanWrite => false;
    public override long Length => throw new NotSupportedException();
    public override long Position
    {
        get => throw new NotSupportedException();
        set => throw new NotSupportedException();
    }
    public override void Flush() { }
    public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
    public override void SetLength(long value) => throw new NotSupportedException();
    public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
}

internal sealed class FakeGitHub : HttpMessageHandler
{
    public const string Api = "https://api.github.com/repos/Bagdasar85/deforum-neo-classic/";
    public const string Downloads = "https://github.com/Bagdasar85/deforum-neo-classic/releases/download/";
    public const string Storage = "https://release-assets.githubusercontent.com/";
    public const string Catalog =
        "https://raw.githubusercontent.com/Bagdasar85/deforum-neo-classic/classic-baseline/tools/release/update.json";
    public const string ManifestName = "Deforum-Neo-Classic-1.039.manifest.json";
    public const string Signature = "SECRET-SIGNATURE";

    private readonly Dictionary<string, Func<HttpResponseMessage>> _routes = new(StringComparer.Ordinal);

    public List<HttpRequestMessage> Requests { get; } = [];

    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        Requests.Add(request);
        var url = request.RequestUri!.AbsoluteUri.Split('?')[0];
        return Task.FromResult(_routes.TryGetValue(url, out var route)
            ? route() : new HttpResponseMessage(HttpStatusCode.NotFound));
    }

    public void Route(string url, Func<HttpResponseMessage> response) => _routes[url] = response;

    public void Bytes(string url, byte[] data) =>
        Route(url, () => new(HttpStatusCode.OK) { Content = new ByteArrayContent(data) });

    public void Json(string url, object value) =>
        Bytes(url, Encoding.UTF8.GetBytes(value as string ?? JsonSerializer.Serialize(value)));

    public void Redirect(string url, string? location) => Route(url, () =>
    {
        var response = new HttpResponseMessage(HttpStatusCode.Found);
        if (location is not null) response.Headers.TryAddWithoutValidation("Location", location);
        return response;
    });

    public void Body(string url, Stream body, long? contentLength = null) => Route(url, () =>
    {
        var content = new StreamContent(body);
        content.Headers.ContentLength = contentLength;
        return new(HttpStatusCode.OK) { Content = content };
    });

    /// <summary>A release download: 302 to the storage host, as GitHub answers.</summary>
    public string Asset(string tag, string name, byte[] data)
    {
        var storage = Storage + "asset/" + name;
        Redirect(Downloads + tag + "/" + name, storage + "?sig=" + Signature);
        Bytes(storage, data);
        return storage;
    }

    public static string Digest(byte[] data) => "sha256:" + Convert.ToHexStringLower(SHA256.HashData(data));

    public static JsonObject AssetJson(string name, byte[] data, int id) => new()
    {
        ["id"] = id,
        ["name"] = name,
        ["state"] = "uploaded",
        ["size"] = data.Length,
        ["digest"] = Digest(data),
    };

    public static JsonObject ReleaseJson(string tag, params JsonObject[] assets) => new()
    {
        ["tag_name"] = tag,
        ["draft"] = false,
        ["prerelease"] = false,
        ["published_at"] = "2026-12-14T00:00:00Z",
        ["assets"] = new JsonArray(assets.Select(a => (JsonNode)a.DeepClone()).ToArray()),
    };

    public static string CatalogJson(string? engine = "1.039", string? manager = null, string minimum = "1.001")
    {
        object Product(string? version, params (string Key, string? Value)[] rest) =>
            rest.ToDictionary(r => r.Key, r => version is null ? null : r.Value);
        return JsonSerializer.Serialize(new Dictionary<string, object>
        {
            ["schema_version"] = 1,
            ["engine"] = Product(engine,
                ("latest_version", engine), ("release_tag", "engine-v" + engine),
                ("manifest_filename", $"Deforum-Neo-Classic-{engine}.manifest.json")),
            ["manager"] = Product(manager,
                ("latest_version", manager), ("minimum_supported_version", minimum),
                ("release_tag", "manager-v" + manager),
                ("download_filename", $"Neo-Classic-Manager-{manager}-win-x64.exe")),
        });
    }

    /// <summary>A complete published stable engine release 1.039 behind an annotated tag.</summary>
    public sealed class Engine
    {
        public required string Manifest { get; init; }
        public byte[] ManifestBytes => Encoding.UTF8.GetBytes(Manifest);
        public byte[] Archive { get; init; } = Contract.Archive;
        public required JsonObject Release { get; init; }
        public string Commit => JsonDocument.Parse(Manifest).RootElement.TryGetProperty("source_commit", out var sha)
            ? sha.GetString()! : new string('0', 40);
    }

    public Engine PublishEngine(string? manifest = null)
    {
        manifest ??= Contract.StableManifest();
        var manifestBytes = Encoding.UTF8.GetBytes(manifest);
        var release = ReleaseJson("engine-v1.039",
            AssetJson(ManifestName, manifestBytes, 1), AssetJson(Contract.FileName, Contract.Archive, 2));
        var engine = new Engine { Manifest = manifest, Release = release };
        Json(Catalog, CatalogJson());
        Publish(engine);
        Asset("engine-v1.039", ManifestName, manifestBytes);
        Asset("engine-v1.039", Contract.FileName, Contract.Archive);
        var annotated = new string('d', 40);
        Json(Api + "git/ref/tags/engine-v1.039", new { @object = new { type = "tag", sha = annotated } });
        Json(Api + "git/tags/" + annotated, new { @object = new { type = "commit", sha = engine.Commit } });
        return engine;
    }

    public void Publish(Engine engine) => Json(Api + "releases/tags/engine-v1.039", engine.Release.ToJsonString());

    public void PublishManager(string version, string minimum = "1.001", string? engine = null)
    {
        Json(Catalog, CatalogJson(engine, version, minimum));
        var name = $"Neo-Classic-Manager-{version}-win-x64.exe";
        Json(Api + "releases/tags/manager-v" + version,
            ReleaseJson("manager-v" + version, AssetJson(name, [1, 2, 3], 9)).ToJsonString());
    }
}
