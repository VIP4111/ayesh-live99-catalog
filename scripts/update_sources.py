#!/usr/bin/env python3
"""Downloads today's copy of the live sources into sources/ (run before build_catalog.py).

  iptv-org/iptv       streams/*.m3u              -> sources/iptv-org/streams/
  iptv-org/database   channels, feeds, logos, blocklist (.csv) -> sources/iptv-org/database/
  Free-TV/IPTV        playlist.m3u8              -> sources/free-tv/

These are the files the iptv-org API itself is built from. Everything is downloaded and checked first;
if any download fails, or comes back much smaller than the copy we have, nothing is changed and the
script exits with an error, so a bad day upstream never empties the catalog.
"""
import io, json, os, shutil, sys, tarfile, time, urllib.request
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, 'sources')
STREAMS = os.path.join(SRC, 'iptv-org', 'streams')
DATABASE = os.path.join(SRC, 'iptv-org', 'database')
IPTV_TAR = 'https://codeload.github.com/iptv-org/iptv/tar.gz/refs/heads/master'
DB_URL = 'https://raw.githubusercontent.com/iptv-org/database/master/data/%s.csv'
FREE_TV = 'https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8'
MIN_KEPT = 0.7          # today's list must hold at least this share of the previous one


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'ayesh-live99-catalog'}), timeout=120) as r:
                return r.read()
        except Exception:
            if i == tries - 1: raise
            time.sleep(5 * (i + 1))


def read_streams(tar_bytes):
    """{file name: content} of streams/*.m3u, and the commit the archive was made from."""
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode='r:gz') as t:
        files = {}
        for m in t.getmembers():
            parts = m.name.split('/')
            if m.isfile() and len(parts) == 3 and parts[1] == 'streams' and parts[2].endswith('.m3u'):
                files[parts[2]] = t.extractfile(m).read()
        return files, t.pax_headers.get('comment')


def check(name, new, old):
    if new == 0 or new < old * MIN_KEPT:
        raise SystemExit('%s: %d entries today, %d before. Nothing was changed.' % (name, new, old))
    print('%s: %d entries (was %d)' % (name, new, old))


def read(path):
    return open(path, 'rb').read() if os.path.exists(path) else b''


def main():
    streams, commit = read_streams(get(IPTV_TAR))
    tables = {n: get(DB_URL % n) for n in ('channels', 'feeds', 'logos', 'blocklist')}
    free_tv = get(FREE_TV)

    count = lambda blobs: sum(b.count(b'#EXTINF') for b in blobs)
    old = [read(os.path.join(STREAMS, f)) for f in os.listdir(STREAMS)] if os.path.isdir(STREAMS) else []
    check('iptv-org streams', count(streams.values()), count(old))
    for n, body in tables.items():
        check('iptv-org ' + n, body.count(b'\n'), read(os.path.join(DATABASE, n + '.csv')).count(b'\n'))
    free_path = os.path.join(SRC, 'free-tv', 'playlist.m3u8')
    check('Free-TV', count([free_tv]), count([read(free_path)]))

    shutil.rmtree(STREAMS, ignore_errors=True)
    for d in (STREAMS, DATABASE, os.path.dirname(free_path)): os.makedirs(d, exist_ok=True)
    for n, body in streams.items(): open(os.path.join(STREAMS, n), 'wb').write(body)
    for n, body in tables.items(): open(os.path.join(DATABASE, n + '.csv'), 'wb').write(body)
    open(free_path, 'wb').write(free_tv)

    manifest = os.path.join(SRC, 'sources_manifest.json')
    if os.path.exists(manifest):
        doc = json.load(open(manifest, encoding='utf-8'))
        for s in doc['sources']:
            if s.get('name') == 'iptv-org/iptv':
                s.update(commit=(commit or '')[:7], entries=count(streams.values()), refreshed=str(date.today()),
                         files=['iptv-org/streams/' + n for n in sorted(streams)])
            elif s.get('name') == 'Free-TV/IPTV':
                s.update(entries=count([free_tv]), refreshed=str(date.today())); s.pop('commit', None)
            elif s.get('id') == 'iptv-org-database':
                s.update(refreshed=str(date.today()), use='broadcast language per channel and feed → tvg-language; logos → tvg-logo; '
                         'is_nsfw → ayesh-adult (hidden +21 section); blocklist → channels removed at the rights holder\'s request; adds no links')
                s.pop('commit', None)
        json.dump(doc, open(manifest, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
