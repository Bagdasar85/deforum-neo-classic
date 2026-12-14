using System.Net;
using System.Text;

namespace NeoClassicManager.Core.Tests;

public sealed class TransportTests
{
    private const string Url = FakeGitHub.Downloads + "engine-v1.039/file.zip";
    private const string Target = FakeGitHub.Storage + "asset/file.zip";

    private readonly FakeGitHub _github = new();

    private async Task<(byte[]? Data, Failure? Failure)> Get(
        string url = Url, int limit = 100, TimeSpan? timeout = null, CancellationToken token = default,
        RequestKind kind = RequestKind.Asset)
    {
        using var transport = new GitHubTransport(_github);
        try
        {
            return (await transport.GetBytesAsync(kind, new Uri(url), limit, timeout ?? TimeSpan.FromSeconds(10),
                token), null);
        }
        catch (OperationFailedException e)
        {
            return (null, e.Failure);
        }
    }

    [Fact]
    public async Task AllowedRedirectIsFollowedWithoutCredentials()
    {
        _github.Redirect(Url, Target + "?sig=x");
        _github.Bytes(Target, [1, 2, 3]);

        var (data, _) = await Get();

        Assert.Equal([1, 2, 3], data);
        Assert.Equal(2, _github.Requests.Count);
        Assert.All(_github.Requests, r =>
        {
            Assert.Null(r.Headers.Authorization);
            Assert.False(r.Headers.Contains("Cookie"));
            Assert.Equal($"neo-classic-manager/{ManagerInfo.Version}", r.Headers.UserAgent.ToString());
        });
    }

    [Fact]
    public void RealHandlerFollowsNothingByItselfAndSendsNothingExtra()
    {
        using var handler = GitHubTransport.CreateHandler();

        Assert.False(handler.AllowAutoRedirect);
        Assert.False(handler.UseCookies);
        Assert.Null(handler.Credentials);
        Assert.Null(handler.SslOptions.RemoteCertificateValidationCallback);
    }

    [Theory]
    [InlineData("https://example.com/file.zip")]
    [InlineData("https://release-assets.githubusercontent.com.example.com/file.zip")]
    [InlineData("https://evil.githubusercontent.com/file.zip")]
    [InlineData("https://raw.githubusercontent.com/other/repo/file.zip")]
    [InlineData("http://release-assets.githubusercontent.com/file.zip")]
    [InlineData("https://user:secret@release-assets.githubusercontent.com/file.zip")]
    [InlineData("https://release-assets.githubusercontent.com:8443/file.zip")]
    [InlineData("https://github.com/other/repository/releases/download/v1/file.zip")]
    [InlineData("https://github.com/Bagdasar85/deforum-neo-classic/releases/download/../../../../x/y")]
    [InlineData("https://github.com/login")]
    [InlineData("ftp://release-assets.githubusercontent.com/file.zip")]
    [InlineData("https://")]
    public async Task UnsafeRedirectIsRefused(string location)
    {
        _github.Redirect(Url, location);

        var (_, failure) = await Get();

        Assert.Equal(FailureKind.UnsafeRedirect, failure?.Kind);
        Assert.Single(_github.Requests); // the target was never requested
        Assert.DoesNotContain("secret", failure!.Detail);
    }

    [Fact]
    public async Task RedirectWithoutAddressAndRedirectLoop()
    {
        _github.Redirect(Url, null);
        Assert.Equal(FailureKind.UnsafeRedirect, (await Get()).Failure?.Kind);

        _github.Requests.Clear();
        _github.Redirect(Url, Target);
        _github.Redirect(Target, Url);
        var (_, failure) = await Get();
        Assert.Equal(FailureKind.UnsafeRedirect, failure?.Kind);
        Assert.Equal(GitHubTransport.MaxRedirects + 1, _github.Requests.Count);
    }

    [Theory]
    [InlineData("Catalog", FakeGitHub.Downloads + "x/y")]
    [InlineData("Catalog",
        "https://raw.githubusercontent.com/Bagdasar85/deforum-neo-classic/main/update.json")]
    [InlineData("Api", "https://api.github.com/repos/other/repo/releases/tags/x")]
    [InlineData("Api", FakeGitHub.Catalog)]
    public async Task EachKindOfRequestHasItsOwnAddresses(string name, string url)
    {
        var kind = Enum.Parse<RequestKind>(name);
        Assert.Equal(FailureKind.UnsafeRedirect, (await Get(url, kind: kind)).Failure?.Kind);
        Assert.Empty(_github.Requests);
    }

    [Fact]
    public async Task LimitHoldsWithAbsentAndWrongContentLength()
    {
        _github.Body(Url, new StalledStream(new byte[500], new EndOfStreamException()));
        Assert.Equal(FailureKind.ResponseTooLarge, (await Get()).Failure?.Kind); // no Content-Length

        _github.Body(Url, new MemoryStream(new byte[500]), contentLength: 10);
        Assert.Equal(FailureKind.ResponseTooLarge, (await Get()).Failure?.Kind);

        _github.Body(Url, new MemoryStream(new byte[50]), contentLength: 60);
        Assert.Equal(FailureKind.InvalidResponse, (await Get()).Failure?.Kind);

        _github.Body(Url, new MemoryStream(new byte[50]), contentLength: 101);
        Assert.Equal(FailureKind.ResponseTooLarge, (await Get()).Failure?.Kind); // refused before reading

        _github.Body(Url, new MemoryStream(new byte[50]));
        Assert.Equal(50, (await Get()).Data!.Length);
    }

    [Theory]
    [InlineData(HttpStatusCode.TooManyRequests, null, null, FailureKind.RateLimited)]
    [InlineData(HttpStatusCode.Forbidden, "0", null, FailureKind.RateLimited)]
    [InlineData(HttpStatusCode.Forbidden, "55", "You have exceeded a secondary rate limit.", FailureKind.RateLimited)]
    [InlineData(HttpStatusCode.Forbidden, "55", "Forbidden", FailureKind.HttpError)]
    [InlineData(HttpStatusCode.InternalServerError, null, null, FailureKind.HttpError)]
    public async Task RateLimitIsRecognized(HttpStatusCode status, string? remaining, string? body, FailureKind kind)
    {
        _github.Route(Url, () =>
        {
            var response = new HttpResponseMessage(status) { Content = new StringContent(body ?? "") };
            if (remaining is not null) response.Headers.Add("x-ratelimit-remaining", remaining);
            response.Headers.Add("x-ratelimit-reset", "1800000000");
            return response;
        });

        var (_, failure) = await Get();

        Assert.Equal(kind, failure?.Kind);
        if (kind == FailureKind.RateLimited) Assert.NotNull(failure!.RetryAfter);
        Assert.Single(_github.Requests); // no retry around the limit
    }

    [Fact]
    public async Task TimeoutWhileReadingTheBody()
    {
        _github.Body(Url, new StalledStream([1, 2, 3]));

        var (_, failure) = await Get(timeout: TimeSpan.FromMilliseconds(200));

        Assert.Equal(FailureKind.Timeout, failure?.Kind);
    }

    [Fact]
    public async Task InactivityLimit()
    {
        _github.Body(Url, new StalledStream([1, 2, 3]));
        using var transport = new GitHubTransport(_github);

        var failure = await Assert.ThrowsAsync<OperationFailedException>(() => transport.DownloadAsync(
            RequestKind.Asset, new Uri(Url), Stream.Null, 100, TimeSpan.FromMinutes(1),
            TimeSpan.FromMilliseconds(200), null, default));

        Assert.Equal(FailureKind.Timeout, failure.Failure.Kind);
        Assert.Contains("inactivity", failure.Message);
    }

    [Fact]
    public async Task CancellationIsNotATimeout()
    {
        _github.Body(Url, new StalledStream([1, 2, 3]));
        using var cancel = new CancellationTokenSource(TimeSpan.FromMilliseconds(100));

        var (_, failure) = await Get(token: cancel.Token);

        Assert.Equal(FailureKind.Cancelled, failure?.Kind);
    }

    [Fact]
    public async Task NetworkFailuresHideSignedQueries()
    {
        _github.Redirect(Url, Target + "?sig=" + FakeGitHub.Signature);
        foreach (var error in new Exception[]
        {
            new HttpRequestException(HttpRequestError.ConnectionError, "failed: " + FakeGitHub.Signature),
            new IOException("lost " + FakeGitHub.Signature),
        })
        {
            _github.Route(Target, () => throw error);
            var (_, failure) = await Get();
            Assert.Equal(FailureKind.NetworkUnavailable, failure?.Kind);
            Assert.DoesNotContain(FakeGitHub.Signature, failure!.Detail);
        }
    }

    [Fact]
    public async Task UnrequestedEncodingIsRejected()
    {
        _github.Route(Url, () =>
        {
            var response = new HttpResponseMessage { Content = new ByteArrayContent(Encoding.ASCII.GetBytes("x")) };
            response.Content.Headers.ContentEncoding.Add("gzip");
            return response;
        });

        Assert.Equal(FailureKind.InvalidResponse, (await Get()).Failure?.Kind);
    }
}
