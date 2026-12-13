"""In-memory stand-in for the parts of the GitHub API that the release tools use."""
import json
import re
import urllib.parse

import github_releases as gh
import release_common as rc


class FakeGitHub:
    """Used as the transport of github_releases.GitHub."""

    def __init__(self, tags=None):
        self.tags = dict(tags or {})
        self.releases, self.blobs, self.requests, self.payloads = [], {}, [], []
        self.failure = None          # 'network', 'garbage' or an HTTP status
        self.fail_upload_of = None
        self.tag_override = None     # tag_name reported by the by-tag endpoint
        self._next = 100

    def _id(self):
        self._next += 1
        return self._next

    def add_release(self, tag, assets, draft=False):
        release = {'id': self._id(), 'tag_name': tag, 'draft': draft, 'prerelease': False,
                   'published_at': None if draft else '2026-01-01T00:00:00Z', 'assets': []}
        self.releases.append(release)
        for name, data in assets.items():
            self._add_asset(release, name, data)
        return release

    def _add_asset(self, release, name, data):
        asset = {'id': self._id(), 'name': name, 'size': len(data), 'state': 'uploaded',
                 'digest': 'sha256:' + rc.sha256(data)}
        self.blobs[asset['id']] = data
        release['assets'].append(asset)
        return asset

    def release(self, tag):
        return next(r for r in self.releases if r['tag_name'] == tag)

    def __call__(self, method, url, headers, data, token, limit):
        self.requests.append((method, url, token))
        if self.failure == 'network':
            raise gh.GitHubError('cannot reach GitHub: simulated')
        if self.failure == 'garbage':
            return 200, b'<html>'
        if self.failure:
            return self.failure, b'{"message":"simulated"}'

        def reply(value, status=200):
            return status, json.dumps(value).encode()

        missing = 404, b'{}'
        parts = urllib.parse.urlsplit(url)
        path = parts.path[len(f'/repos/{gh.REPOSITORY}'):]
        query = urllib.parse.parse_qs(parts.query)
        if method == 'POST' and path == '/releases':
            payload = json.loads(data)
            self.payloads.append(payload)
            release = self.add_release(payload['tag_name'], {}, draft=payload['draft'])
            return reply(release, 201)
        if method == 'POST' and re.fullmatch(r'/releases/\d+/assets', path):
            release = next(r for r in self.releases if r['id'] == int(path.split('/')[2]))
            name = query['name'][0]
            if name == self.fail_upload_of:
                return 502, b'bad gateway'
            return reply(self._add_asset(release, name, data), 201)
        if method != 'GET':
            raise AssertionError(f'unexpected {method} {url}')
        if path.startswith('/releases/tags/'):
            tag = path.rsplit('/', 1)[1]
            for release in self.releases:
                if release['tag_name'] == tag and not release['draft']:
                    return reply(dict(release, tag_name=self.tag_override or tag))
            return missing
        if path == '/releases':
            visible = [r for r in self.releases if token or not r['draft']]
            page = int(query['page'][0])
            return reply(visible[(page - 1) * 100:page * 100])
        if path.startswith('/releases/assets/'):
            return 200, self.blobs[int(path.rsplit('/', 1)[1])]
        if path.startswith('/releases/'):
            return reply(next(r for r in self.releases if r['id'] == int(path.rsplit('/', 1)[1])))
        if path.startswith('/git/ref/tags/'):
            tag = path.rsplit('/', 1)[1]
            if tag not in self.tags:
                return missing
            return reply({'object': {'type': 'commit', 'sha': self.tags[tag]}})
        return missing
