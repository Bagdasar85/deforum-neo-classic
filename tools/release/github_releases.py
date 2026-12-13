"""Minimal GitHub Releases client for the official repository. Standard library only.

It can read releases, create a draft and upload assets to it. It deliberately has no
call that edits, publishes or deletes anything.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import release_common as rc

REPOSITORY = 'Bagdasar85/deforum-neo-classic'
API = f'https://api.github.com/repos/{REPOSITORY}'
UPLOADS = f'https://uploads.github.com/repos/{REPOSITORY}'
MAX_RESPONSE_SIZE = 4 * 1024 * 1024
MAX_RELEASE_PAGES = 20
TIMEOUT = 60


class GitHubError(Exception):
    """Network or API failure: the state on GitHub could not be determined."""


def download_url(tag, filename):
    """The only form of public asset URL; catalogs never supply URLs of their own."""
    return f'https://github.com/{REPOSITORY}/releases/download/{tag}/{filename}'


def urllib_transport(method, url, headers, data, token, limit):
    """Return (status, body). `body` is at most limit + 1 bytes."""
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    if token:
        # Unredirected: asset downloads redirect to a storage host that must not see the token.
        request.add_unredirected_header('Authorization', f'Bearer {token}')
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            if not response.geturl().startswith('https://'):
                raise GitHubError('redirected to a non-HTTPS address')
            return response.status, response.read(limit + 1)
    except urllib.error.HTTPError as e:
        return e.code, e.read(4096)
    except GitHubError:
        raise
    except Exception as e:  # URLError, timeouts, TLS and protocol errors
        raise GitHubError(f'cannot reach GitHub: {e}') from None


class GitHub:
    def __init__(self, token=None, transport=urllib_transport):
        self.token = token or None
        self._transport = transport

    def _request(self, method, url, data=None, content_type=None,
                 accept='application/vnd.github+json', limit=MAX_RESPONSE_SIZE):
        headers = {'Accept': accept, 'User-Agent': 'deforum-neo-classic-release-tools',
                   'X-GitHub-Api-Version': '2022-11-28'}
        if content_type:
            headers['Content-Type'] = content_type
        status, body = self._transport(method, url, headers, data, self.token, limit)
        if len(body) > limit:
            raise GitHubError(f'response from {url} exceeds {limit} bytes')
        return status, body

    def _json(self, method, url, payload=None, data=None, content_type=None, expect=200):
        """Decoded response, or None for 404 on a GET."""
        if payload is not None:
            data, content_type = json.dumps(payload).encode('utf-8'), 'application/json'
        status, body = self._request(method, url, data, content_type)
        if status == 404 and method == 'GET':
            return None
        if status != expect:
            raise GitHubError(f'{method} {url} returned HTTP {status}: '
                              f'{body[:300].decode("utf-8", "replace")}')
        try:
            return json.loads(body.decode('utf-8'))
        except (ValueError, RecursionError):
            raise GitHubError(f'{method} {url} did not return JSON') from None

    def release_by_tag(self, tag):
        """The published release of a tag, or None. Drafts are not returned by this endpoint."""
        release = self._json('GET', f'{API}/releases/tags/{urllib.parse.quote(tag, safe="")}')
        if release is not None and not isinstance(release, dict):
            raise GitHubError('unexpected release response')
        return release

    def releases_for_tag(self, tag):
        """Every visible release of a tag, drafts included when the token has push access."""
        found = []
        for page in range(1, MAX_RELEASE_PAGES + 1):
            releases = self._json('GET', f'{API}/releases?per_page=100&page={page}')
            if not isinstance(releases, list):
                raise GitHubError('cannot list releases')
            found.extend(r for r in releases if isinstance(r, dict) and r.get('tag_name') == tag)
            if len(releases) < 100:
                return found
        raise GitHubError('too many releases to search')

    def release_by_id(self, release_id):
        release = self._json('GET', f'{API}/releases/{int(release_id)}')
        if not isinstance(release, dict):
            raise GitHubError(f'release {release_id} is not readable')
        return release

    def tag_commit(self, tag):
        """Commit the tag points to (annotated tags are followed), or None if there is no such tag."""
        ref = self._json('GET', f'{API}/git/ref/tags/{urllib.parse.quote(tag, safe="")}')
        for _ in range(5):
            if ref is None:
                return None
            target = ref.get('object') if isinstance(ref, dict) else None
            if not isinstance(target, dict) or not re.fullmatch(r'[0-9a-f]{40,64}', str(target.get('sha'))):
                raise GitHubError(f'unexpected response for tag {tag}')
            if target.get('type') == 'commit':
                return target['sha']
            if target.get('type') != 'tag':
                break
            ref = self._json('GET', f'{API}/git/tags/{target["sha"]}')
        raise GitHubError(f'tag {tag} does not resolve to a commit')

    def download_asset(self, asset_id, limit=rc.MAX_ARCHIVE_SIZE):
        url = f'{API}/releases/assets/{int(asset_id)}'
        status, body = self._request('GET', url, accept='application/octet-stream', limit=limit)
        if status != 200:
            raise GitHubError(f'asset download returned HTTP {status}')
        return body

    def create_draft_release(self, tag, commit, name, body):
        return self._json('POST', f'{API}/releases', expect=201, payload={
            'tag_name': tag, 'target_commitish': commit, 'name': name, 'body': body,
            'draft': True, 'prerelease': False})

    def upload_asset(self, release_id, name, data):
        url = f'{UPLOADS}/releases/{int(release_id)}/assets?name={urllib.parse.quote(name, safe="")}'
        return self._json('POST', url, data=data, content_type='application/octet-stream', expect=201)
