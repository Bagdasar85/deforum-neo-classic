using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Text;

namespace NeoClassicManager.Core;

/// <summary>Implementation limits, not user settings.</summary>
public sealed record TransportTimeouts
{
    public TimeSpan Catalog { get; init; } = TimeSpan.FromSeconds(15);
    public TimeSpan Api { get; init; } = TimeSpan.FromSeconds(20);
    public TimeSpan Manifest { get; init; } = TimeSpan.FromSeconds(20);
    public TimeSpan Archive { get; init; } = TimeSpan.FromSeconds(120);
    public TimeSpan ArchiveInactivity { get; init; } = TimeSpan.FromSeconds(30);
}

internal enum RequestKind { Catalog, Api, Asset }

/// <summary>
/// HTTPS GET against the official repository only. Redirects are followed here, one at a time, after each target
/// has been checked. No credentials or cookies exist, so none can be forwarded. A deadline covers the whole
/// request including the response body.
/// </summary>
public sealed class GitHubTransport : IDisposable
{
    internal const int MaxRedirects = 5;
    private const int MaxErrorBody = 4096;

    private readonly HttpClient _client;

    public GitHubTransport(TransportTimeouts? timeouts = null)
        : this(CreateHandler(), timeouts) { }

    /// <summary>For tests. The handler must not follow redirects itself.</summary>
    internal GitHubTransport(HttpMessageHandler handler, TransportTimeouts? timeouts = null)
    {
        _client = new HttpClient(handler) { Timeout = Timeout.InfiniteTimeSpan };
        Timeouts = timeouts ?? new();
    }

    public TransportTimeouts Timeouts { get; }

    public void Dispose() => _client.Dispose();

    /// <summary>Normal TLS certificate validation and the system proxy, without any stored credentials.</summary>
    internal static SocketsHttpHandler CreateHandler() => new()
    {
        AllowAutoRedirect = false,
        UseCookies = false,
        AutomaticDecompression = DecompressionMethods.None,
    };

    /// <summary>
    /// The host allowlist. Release downloads answer 302 to release-assets.githubusercontent.com (observed, and
    /// listed by GitHub for release assets); objects.githubusercontent.com is GitHub's other documented host.
    /// </summary>
    internal static bool IsAllowed(RequestKind kind, Uri url)
    {
        if (!url.IsAbsoluteUri || url.Scheme != Uri.UriSchemeHttps || !url.IsDefaultPort || url.UserInfo.Length > 0)
            return false;
        bool Path(string prefix) => url.AbsolutePath.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
        return kind switch
        {
            RequestKind.Catalog => url.Host == OfficialRepository.Catalog.Host
                && url.AbsolutePath == OfficialRepository.Catalog.AbsolutePath,
            RequestKind.Api => url.Host == "api.github.com" && Path($"/repos/{OfficialRepository.Name}/"),
            _ => url.Host is "release-assets.githubusercontent.com" or "objects.githubusercontent.com"
                || (url.Host == "github.com" && Path($"/{OfficialRepository.Name}/releases/download/")),
        };
    }

    internal async Task<byte[]> GetBytesAsync(
        RequestKind kind, Uri url, int limit, TimeSpan timeout, CancellationToken token)
    {
        using var buffer = new MemoryStream();
        await DownloadAsync(kind, url, buffer, limit, timeout, inactivity: null, received: null, token)
            .ConfigureAwait(false);
        return buffer.ToArray();
    }

    /// <summary>Streams the body into <paramref name="destination"/>, never more than <paramref name="limit"/> bytes.</summary>
    internal async Task DownloadAsync(
        RequestKind kind, Uri url, Stream destination, long limit, TimeSpan timeout, TimeSpan? inactivity,
        Action<long>? received, CancellationToken token)
    {
        using var deadline = new CancellationTokenSource(timeout);
        using var idle = new CancellationTokenSource();
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(token, deadline.Token, idle.Token);
        void Alive()
        {
            if (inactivity is { } limitIdle) idle.CancelAfter(limitIdle);
        }

        var current = url;
        try
        {
            token.ThrowIfCancellationRequested();
            Alive();
            for (int redirects = 0; ; redirects++)
            {
                if (!IsAllowed(kind, current))
                    throw new OperationFailedException(FailureKind.UnsafeRedirect,
                        $"refused {Describe(current)}: not an official GitHub address");
                using var request = Request(kind, current);
                using var response = await _client
                    .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, linked.Token).ConfigureAwait(false);

                if (response.StatusCode is HttpStatusCode.MovedPermanently or HttpStatusCode.Found
                    or HttpStatusCode.SeeOther or HttpStatusCode.TemporaryRedirect
                    or HttpStatusCode.PermanentRedirect)
                {
                    if (redirects >= MaxRedirects)
                        throw new OperationFailedException(FailureKind.UnsafeRedirect, "too many redirects");
                    var location = response.Headers.Location
                        ?? throw new OperationFailedException(FailureKind.UnsafeRedirect,
                            "redirect without a usable address");
                    if (!location.IsAbsoluteUri && !Uri.TryCreate(current, location, out location))
                        throw new OperationFailedException(FailureKind.UnsafeRedirect, "malformed redirect address");
                    current = location;
                    Alive();
                    continue;
                }
                if (response.StatusCode != HttpStatusCode.OK)
                    throw await StatusFailure(current, response, linked.Token).ConfigureAwait(false);

                await CopyAsync(response, destination, limit, Alive, received, linked.Token).ConfigureAwait(false);
                return;
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested)
        {
            throw new OperationFailedException(FailureKind.Cancelled, "cancelled");
        }
        catch (OperationCanceledException)
        {
            throw new OperationFailedException(FailureKind.Timeout, idle.IsCancellationRequested
                ? $"{Describe(current)}: no data received within the inactivity limit"
                : $"{Describe(current)}: not finished within {timeout.TotalSeconds:0.###} s");
        }
        catch (HttpRequestException e)
        {
            // The exception message is not used: it may quote the address with its signed query.
            throw new OperationFailedException(FailureKind.NetworkUnavailable,
                $"{Describe(current)}: {e.HttpRequestError}");
        }
        catch (IOException e)
        {
            throw new OperationFailedException(FailureKind.NetworkUnavailable,
                $"{Describe(current)}: connection lost ({e.GetType().Name})");
        }
    }

    private static HttpRequestMessage Request(RequestKind kind, Uri url)
    {
        var request = new HttpRequestMessage(HttpMethod.Get, url);
        request.Headers.UserAgent.Add(new ProductInfoHeaderValue("neo-classic-manager", ManagerInfo.Version));
        request.Headers.Accept.ParseAdd(kind == RequestKind.Api ? "application/vnd.github+json" : "*/*");
        if (kind == RequestKind.Api) request.Headers.Add("X-GitHub-Api-Version", "2022-11-28");
        return request;
    }

    private static async Task CopyAsync(
        HttpResponseMessage response, Stream destination, long limit, Action alive, Action<long>? received,
        CancellationToken token)
    {
        if (response.Content.Headers.ContentEncoding.Any(e => !e.Equals("identity", StringComparison.OrdinalIgnoreCase)))
            throw new OperationFailedException(FailureKind.InvalidResponse, "unrequested content encoding");
        var declared = response.Content.Headers.ContentLength;
        if (declared > limit)
            throw new OperationFailedException(FailureKind.ResponseTooLarge, $"response exceeds {limit} bytes");

        using var body = await response.Content.ReadAsStreamAsync(token).ConfigureAwait(false);
        var buffer = new byte[65536];
        long total = 0;
        while (true)
        {
            alive();
            int read = await body.ReadAsync(buffer, token).ConfigureAwait(false);
            token.ThrowIfCancellationRequested();
            if (read == 0) break;
            total += read;
            // Counted here as well: Content-Length may be absent or wrong.
            if (total > limit)
                throw new OperationFailedException(FailureKind.ResponseTooLarge, $"response exceeds {limit} bytes");
            try
            {
                destination.Write(buffer, 0, read);
            }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException)
            {
                throw new OperationFailedException(FailureKind.FileSystem, $"cannot write the download: {e.Message}");
            }
            received?.Invoke(total);
        }
        if (declared is { } length && length != total)
            throw new OperationFailedException(FailureKind.InvalidResponse,
                $"received {total} bytes, Content-Length announced {length}");
    }

    private static async Task<OperationFailedException> StatusFailure(
        Uri url, HttpResponseMessage response, CancellationToken token)
    {
        int status = (int)response.StatusCode;
        string? Header(string name) =>
            response.Headers.TryGetValues(name, out var values) ? values.FirstOrDefault() : null;

        if (status is 403 or 429)
        {
            bool limited = status == 429 || response.Headers.RetryAfter is not null
                || Header("x-ratelimit-remaining") == "0";
            if (!limited)
            {
                // A secondary rate limit is announced only in the body.
                using var body = await response.Content.ReadAsStreamAsync(token).ConfigureAwait(false);
                var start = new byte[MaxErrorBody];
                int read = await body.ReadAtLeastAsync(start, start.Length, false, token).ConfigureAwait(false);
                limited = Encoding.UTF8.GetString(start, 0, read)
                    .Contains("rate limit", StringComparison.OrdinalIgnoreCase);
            }
            if (limited)
                return new(FailureKind.RateLimited, $"{Describe(url)}: HTTP {status}, rate limit",
                    RetryTime(response, Header("x-ratelimit-reset")));
        }
        return new(FailureKind.HttpError, $"{Describe(url)}: HTTP {status}")
        {
            Status = status,
        };
    }

    private static DateTimeOffset? RetryTime(HttpResponseMessage response, string? reset)
    {
        if (response.Headers.RetryAfter?.Delta is { } delta) return DateTimeOffset.UtcNow + delta;
        if (response.Headers.RetryAfter?.Date is { } date) return date;
        return long.TryParse(reset, NumberStyles.None, CultureInfo.InvariantCulture, out var seconds)
            && seconds < 253402300800 ? DateTimeOffset.FromUnixTimeSeconds(seconds) : null;
    }

    /// <summary>Host only for the storage hosts, whose paths and queries are signed.</summary>
    private static string Describe(Uri url) =>
        !url.IsAbsoluteUri ? "a relative address"
        : url.Host.EndsWith(".githubusercontent.com", StringComparison.Ordinal) && url.Host != "raw.githubusercontent.com"
            ? $"{url.Scheme}://{url.Host}"
            : $"{url.Scheme}://{url.Host}{url.AbsolutePath}";
}
