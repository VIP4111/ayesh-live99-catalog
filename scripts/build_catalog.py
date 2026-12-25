#!/usr/bin/env python3
"""Builds the unified free catalog.

Reads every M3U/M3U8/JSON/CSV file under sources/ (plus the extra lists named in sources_urls.txt,
one URL per line, saved under sources/remote/) and writes:

  dist/channels.m3u   every live channel: http-only ones carry ayesh-flag="insecure" (the app tries them over HTTPS),
                      ones that need Referer/User-Agent carry them as http-referrer / http-user-agent (plus
                      ayesh-flag="headers" for app versions before 1.0.29), and ayesh-status="dead|blocked"
                      comes from the last link check (reports/health.json, or its short form reports/status.json)
  dist/movies.json    {"movies":[...]}
  dist/series.json    {"series":[{..., "episodes":[...]}]}
  dist/build_log.json raw count and count after exact de-duplication (same URL + same kind), per file and per kind
  reports/collected_links.json  every collected link, kept even when it is not in dist (input of check_streams.py)

Nothing is dropped silently: films/episodes that cannot go into the app (http://, needs headers, no URL)
are counted in build_log.json and kept in collected_links.json with the reason.
sources/app-previous/ is read first so the owner's 203 channels and 27 films stay at the top, unchanged.
With --publish, the dist files are copied to the repository root (the public catalog repository serves them from
there), unless today's channel list is much smaller than the published one.
With --app, the dist files are also copied to app/src/main/assets/ (fallback_ar.m3u, movies.json, series.json).
"""
import csv, glob, hashlib, io, json, os, re, shutil, sys, urllib.parse, urllib.request
from collections import Counter, OrderedDict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC, DIST, REPORTS = (os.path.join(ROOT, d) for d in ('sources', 'dist', 'reports'))
VIDEO_EXT = ('.mp4', '.mkv', '.avi', '.mov', '.webm', '.m4v')
ATTR = re.compile(r'([\w-]+)="([^"]*)"')
SUFFIX = re.compile(r'\.([a-zA-Z]{2})(@|$)')
VLCOPT = re.compile(r'#EXTVLCOPT:\s*http-(referrer|user-agent)\s*=\s*(.+)', re.I)


def rel(p): return os.path.relpath(p, ROOT)


# ---------------- readers: each yields dicts with kind live|movie|series|episode ----------------

def read_m3u(text, path):
    base = os.path.basename(path)
    file_cc = base.split('_')[0].split('.')[0]
    file_cc = file_cc.lower() if len(file_cc) == 2 and 'iptv-org' in path else None
    cur, opts = None, []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('#EXTINF'):
            cur = {'line': line, 'attrs': {k.lower(): v for k, v in ATTR.findall(line)},
                   'title': line.rsplit(',', 1)[-1].strip() if ',' in line else ''}
            opts = []
        elif line.startswith(('#EXTVLCOPT', '#KODIPROP')):
            opts.append(line)
        elif line and not line.startswith('#'):
            e = cur or {'line': '', 'attrs': {}, 'title': ''}
            a = e['attrs']
            low = e['line'].lower()
            kind = (a.get('tvg-type') or a.get('type') or '').lower()
            if kind not in ('live', 'movie', 'series', 'episode'):
                # iptv-org and Free-TV are channel lists: a channel served as .mp4 is still a channel
                channel_list = 'iptv-org' in path or 'free-tv' in path or 'fallback_ar' in path
                kind = 'movie' if not channel_list and line.lower().split('?')[0].endswith(VIDEO_EXT) else 'live'
            country = (a.get('tvg-country') or '').split(';')[0].strip().lower() or None
            if not country:
                m = SUFFIX.search(a.get('tvg-id') or '')
                country = m.group(1).lower() if m else file_cc
            hdr = {'referrer': a.get('http-referrer'), 'user-agent': a.get('http-user-agent')}
            for o in opts:
                m = VLCOPT.match(o)
                if m: hdr[m.group(1).lower()] = m.group(2).strip()
            yield {'kind': kind, 'title': e['title'], 'url': line, 'referrer': hdr['referrer'], 'user_agent': hdr['user-agent'], 'tvg_id': a.get('tvg-id') or None,
                   'image': a.get('tvg-logo') or None, 'country': country, 'group': a.get('group-title') or None,
                   'needs_headers': bool(opts) or 'http-referrer' in low or 'http-user-agent' in low,
                   'subtitles': [s for s in [a.get('subtitles') or a.get('tvg-subtitles')] if s]}
            cur, opts = None, []


def _list(v): return v if isinstance(v, list) else ([v] if v not in (None, '') else [])


def _subs(o):
    out = []
    for s in _list(o.get('subtitles') or o.get('subtitle') or o.get('subs')):
        if isinstance(s, str): out.append(s)
        elif isinstance(s, dict) and s.get('url'): out.append(s)
    return out


def read_json(text, path):
    doc = json.loads(text)
    def movie(o, kind='movie'):
        return {'kind': kind, 'id': o.get('id'), 'title': o.get('title') or o.get('name') or '',
                'url': o.get('url') or o.get('stream_url') or o.get('link'), 'image': o.get('poster') or o.get('image') or o.get('logo'),
                'genres': _list(o.get('genres') or o.get('genre')), 'license': o.get('license'), 'country': o.get('country'),
                'subtitles': _subs(o), 'year': o.get('year'), 'source': o.get('source')}
    if isinstance(doc, list): doc = {'movies': doc}
    for o in doc.get('movies', []) or []:
        yield movie(o)
    for o in (doc.get('channels') or doc.get('live') or []):
        e = movie(o, 'live'); e['tvg_id'] = o.get('tvg_id') or o.get('id'); yield e
    for s in doc.get('series', []) or []:
        sid = s.get('id') or s.get('title')
        show = {'kind': 'series', 'id': sid, 'title': s.get('title') or '', 'image': s.get('poster') or s.get('image'),
                'genres': _list(s.get('genres')), 'year': s.get('year'), 'url': None, 'license': s.get('license')}
        yield show
        eps = list(s.get('episodes', []) or [])
        for season in s.get('seasons', []) or []:
            for ep in season.get('episodes', []) or []:
                eps.append(dict(ep, season=ep.get('season', season.get('season') or season.get('number'))))
        for ep in eps:
            yield {'kind': 'episode', 'series_id': sid, 'id': ep.get('id'), 'title': ep.get('title') or '',
                   'url': ep.get('url'), 'season': ep.get('season'), 'episode': ep.get('episode') or ep.get('number'),
                   'subtitles': _subs(ep)}


def read_csv(text, path):
    for row in csv.DictReader(io.StringIO(text)):
        r = {(k or '').strip().lower(): (v or '').strip() for k, v in row.items()}
        kind = (r.get('type') or r.get('kind') or 'movie').lower()
        if kind == 'channel': kind = 'live'
        series_id = r.get('series_id') or r.get('series') or None
        if kind == 'series' and r.get('url'): kind = 'episode'
        yield {'kind': kind, 'id': r.get('id') or None, 'title': r.get('title') or r.get('name') or '', 'url': r.get('url') or None,
               'image': r.get('poster') or r.get('logo') or r.get('image') or None,
               'genres': [g.strip() for g in re.split(r'[;|]', r.get('genres') or r.get('genre') or '') if g.strip()],
               'country': (r.get('country') or '').lower() or None, 'series_id': series_id, 'series_title': r.get('series') or None,
               'season': r.get('season') or None, 'episode': r.get('episode') or None, 'tvg_id': r.get('tvg_id') or None,
               'subtitles': [s for s in re.split(r'[;|]\s*', r.get('subtitles') or r.get('subtitle') or '') if s],
               'license': r.get('license') or None}


READERS = {'.m3u': read_m3u, '.m3u8': read_m3u, '.json': read_json, '.csv': read_csv}
SKIP_JSON = {'sources_manifest.json', 'ia_movies_raw.json', 'global_channels.json'}


def fetch_remote_lists():
    """Downloads the lists in sources_urls.txt into sources/remote/. Failures are logged, not fatal."""
    path = os.path.join(ROOT, 'sources_urls.txt')
    log = []
    if not os.path.exists(path): return log
    os.makedirs(os.path.join(SRC, 'remote'), exist_ok=True)
    for url in [l.strip() for l in open(path, encoding='utf-8') if l.strip() and not l.startswith('#')]:
        name = re.sub(r'[^\w.-]+', '_', urllib.parse.urlparse(url).path.strip('/'))[-80:] or 'list'
        ext = os.path.splitext(name)[1].lower()
        if ext not in READERS: name += '.m3u'
        dest = os.path.join(SRC, 'remote', hashlib.sha1(url.encode()).hexdigest()[:8] + '_' + name)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'ayesh-live99-catalog'}), timeout=60) as r:
                open(dest, 'wb').write(r.read())
            log.append({'url': url, 'file': rel(dest), 'ok': True})
        except Exception as e:
            log.append({'url': url, 'ok': False, 'error': str(e)[:200]})
    return log


def source_files():
    files = [p for p in glob.glob(os.path.join(SRC, '**', '*'), recursive=True)
             if os.path.isfile(p) and os.path.splitext(p)[1].lower() in READERS and os.path.basename(p) not in SKIP_JSON
             and not p.endswith('_raw.json')]
    # Free-TV's playlist.m3u8 is the concatenation of playlists/*.m3u8: read the per-country files only once.
    files = [p for p in files if not (os.sep + 'free-tv' + os.sep + 'playlists' + os.sep) in p]
    # iptv-org/database is metadata (channel languages), not a playlist
    files = [p for p in files if not (os.sep + 'iptv-org' + os.sep + 'database' + os.sep) in p]
    prev = sorted(p for p in files if os.sep + 'app-previous' + os.sep in p)
    # recent_movies.json (daily, with subtitles) wins over the older one-time collections of the same films
    return prev + sorted((p for p in files if p not in prev), key=lambda p: (os.path.basename(p) != 'recent_movies.json', p))


# Sets whose rights were vetted by a curator or a government publisher (short_films is
# not one: its recent items are festival shorts re-uploaded with a false PD mark). Anything else
# (community uploads to Internet Archive, where the uploader picks the licence) is only
# kept when its own title year makes a free status plausible: works up to 1963 often
# lapsed into the public domain; a modern commercial feature marked "CC" by a stranger
# is almost always a pirate upload, so it is left out.
CURATED_SOURCES = ('Internet Archive/prelinger', 'Internet Archive/ephemera',
                   'Internet Archive/nasa', 'Internet Archive/FedFlix', 'Internet Archive/blender',
                   'Internet Archive/classic_cartoons', 'Internet Archive/vintage_cartoons', 'Library of Congress')
YEAR_RE = re.compile(r'\b(19[0-9]{2}|20[0-9]{2})\b')
# Owner's rule (2026-12-22): films and series from 2022 on only. Production year = the
# earliest year written in the title, else the item's year field. Unknown years are left
# out, since an upload date is not a production year. Live channels are not affected.
MIN_YEAR = 2022
THIS_YEAR = __import__('datetime').date.today().year
def production_year(title, year=None):
    # numbers after this year ("Bravo Papa 2040", "Film No. 2041") are not years
    ys = [int(y) for y in YEAR_RE.findall(title or '') if int(y) <= THIS_YEAR]
    if ys: return min(ys)
    ys = [int(y) for y in YEAR_RE.findall(str(year or '')) if int(y) <= THIS_YEAR]
    return ys[0] if ys else None
# NASA video files end with a YYMMDD date code (Artemis_I_Mission_Highlights_221211):
# that is the event date, so it counts as the production year.
NASA_DATE = re.compile(r'[_ ](\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:\.(?:mp4|mov|mxf))?$', re.I)
def tidy_nasa_title(title):
    m = NASA_DATE.search(title or '')
    if not m or YEAR_RE.search(title[:m.start()]): return title
    name = re.sub(r'[_]+', ' ', title[:m.start()]).strip()
    return '%s (20%s)' % (name, m.group(1))


def recent_enough(title, year=None):
    y = production_year(title, year)
    return y is not None and y >= MIN_YEAR


def implausible_free(title, source):
    if source and source.startswith(CURATED_SOURCES): return False
    years = [int(y) for y in YEAR_RE.findall(title or '')]
    return bool(years) and min(years) >= 1964


def load_database():
    """iptv-org/database tables. A feed id ("SD", "HD"...) repeats across channels, so feeds and logos are
    always looked up as channel + feed, then by channel alone (its main feed)."""
    def rows(name):
        p = os.path.join(SRC, 'iptv-org', 'database', name + '.csv')
        if not os.path.exists(p): return []
        with open(p, encoding='utf-8', newline='') as f: return list(csv.DictReader(f))
    db = {'langs': {}, 'logos': {}, 'adult': set(), 'removed': set()}
    # main feeds first, so that the channel-only key holds the main feed's languages
    for r in sorted(rows('feeds'), key=lambda r: r.get('is_main') != 'TRUE'):
        ls = [x for x in (r.get('languages') or '').split(';') if x]
        if ls: db['langs'].setdefault(r['channel'] + '@' + r['id'], ls); db['langs'].setdefault(r['channel'], ls)
    # current logos the app can draw (it has no SVG or AVIF decoder); channel-wide logos before feed ones
    for r in sorted(rows('logos'), key=lambda r: bool(r.get('feed'))):
        if r.get('in_use') != 'TRUE' or r.get('format') in ('SVG', 'AVIF') or not https(r.get('url')): continue
        if r.get('feed'): db['logos'].setdefault(r['channel'] + '@' + r['feed'], r['url'])
        db['logos'].setdefault(r['channel'], r['url'])
    for r in rows('channels'):
        if (r.get('is_nsfw') or '').upper() == 'TRUE' or 'xxx' in (r.get('categories') or '').split(';'): db['adult'].add(r['id'])
    for r in rows('blocklist'):
        if r.get('reason') == 'nsfw': db['adult'].add(r['channel'])
        elif r.get('reason') == 'dmca': db['removed'].add(r['channel'])
    return db


def r_id(e): return (e.get('tvg_id') or '').split('~')[0].split('@')[0]


def by_feed(table, tvg_id):
    return table.get(tvg_id) or table.get(tvg_id.split('@')[0])


def https(u): return isinstance(u, str) and u.lower().startswith('https://')


def main(argv):
    remote_log = fetch_remote_lists()
    os.makedirs(DIST, exist_ok=True); os.makedirs(REPORTS, exist_ok=True)
    seen = set()                      # (kind, url) exact duplicates
    # Status of each link from the last check (reports/health.json), written as ayesh-status on channels
    health = {}
    hp = os.path.join(REPORTS, 'health.json')
    if os.path.exists(hp):
        report = json.load(open(hp, encoding='utf-8'))
        for it in report.get('items', []):
            # older checks did not send a stream's own headers, so their answer says nothing about it
            if 'needs_headers' in it.get('flags', []) and not report.get('headers_sent'): continue
            health.setdefault(it['url'], it.get('class'))
    sp = os.path.join(REPORTS, 'status.json')
    if not health and os.path.exists(sp): health = json.load(open(sp, encoding='utf-8'))
    # Official global channels (free stream from the broadcaster's own domain): ayesh-official="1"
    op = os.path.join(SRC, 'official', 'global_channels.json')
    official = {c['url'] for c in json.load(open(op, encoding='utf-8'))} if os.path.exists(op) else set()
    db = load_database()
    per_file, raw_kind, kept_kind, skipped = OrderedDict(), Counter(), Counter(), Counter()
    channels, movies, collected = [], [], []
    shows = OrderedDict()             # series id -> show dict
    used_ids = set()

    for path in source_files():
        r = rel(path)
        try:
            entries = list(READERS[os.path.splitext(path)[1].lower()](open(path, encoding='utf-8', errors='replace').read(), r))
        except Exception as e:
            per_file[r] = {'error': str(e)[:200]}; continue
        stat = Counter()
        for e in entries:
            kind = e['kind']
            stat['raw'] += 1; raw_kind[kind] += 1
            if kind == 'series':
                sid = str(e['id'])
                if sid not in shows:
                    shows[sid] = {'id': sid, 'title': e['title'], 'year': e.get('year'), 'poster': e['image'] if https(e['image']) else None,
                                  'genres': e.get('genres') or [], 'episodes': []}
                    kept_kind['series'] += 1
                continue
            url = e.get('url')
            note = None
            flag = None               # kept in the app with a badge (owner asked for every channel)
            if not url: note = 'no_url'
            elif (kind, url) in seen: note = 'duplicate'
            elif kind == 'live' and r_id(e) in db['removed'] and 'app-previous' not in r: note = 'removed_by_rights_holder'
            elif not https(url):
                if kind == 'live': flag = 'insecure'
                else: note = 'http_only'
            elif e.get('needs_headers'):
                if kind == 'live': flag = 'headers'
                else: note = 'needs_headers'
            collected.append({'kind': kind, 'file': r, 'title': e['title'], 'url': url, 'in_dist': note is None,
                              'note': note or flag, 'needs_headers': bool(e.get('needs_headers')),
                              'referrer': e.get('referrer'), 'user_agent': e.get('user_agent'), 'license': e.get('license')})
            if flag and note is None: stat[flag] += 1; skipped['in_app_' + flag] += 1
            if note: skipped[note] += 1; stat[note] += 1
            if url and (kind, url) not in seen: seen.add((kind, url)); stat['unique'] += 1
            if note: continue
            stat['in_dist'] += 1; kept_kind[kind] += 1
            subs = [s for s in e.get('subtitles') or [] if https(s if isinstance(s, str) else s.get('url'))]
            if kind == 'live':
                tid = e.get('tvg_id') or ''
                if not tid or tid in used_ids:
                    tid = (tid or re.sub(r'\W+', '', e['title'])[:40] or 'ch') + '~' + hashlib.sha1(url.encode()).hexdigest()[:8]
                used_ids.add(tid)
                attrs = 'tvg-id="%s"' % tid.replace('"', '')
                if e.get('country'): attrs += ' tvg-country="%s"' % e['country'].upper()
                base_id = (e.get('tvg_id') or '').split('~')[0]
                ls = by_feed(db['langs'], base_id)
                if ls: attrs += ' tvg-language="%s"' % ';'.join(ls)
                if r_id(e) in db['adult'] or re.search(r'\b(xxx|adult)\b', e.get('group') or '', re.I):
                    attrs += ' ayesh-adult="1"'; skipped['adult'] += 1
                logo = e['image'] if https(e.get('image')) else by_feed(db['logos'], base_id)
                if logo: attrs += ' tvg-logo="%s"' % logo.replace('"', '')
                if e.get('group'): attrs += ' group-title="%s"' % e['group'].replace('"', '')
                status = health.get(url)
                geo = 'Ⓖ' in (e['title'] or '') or '[geo-blocked]' in (e['title'] or '').lower()
                if status in ('dead', 'blocked'): attrs += ' ayesh-status="%s"' % status
                elif geo: attrs += ' ayesh-status="geo"'; skipped['geo_blocked'] += 1
                if flag: attrs += ' ayesh-flag="%s"' % flag
                for name, value in (('http-referrer', e.get('referrer')), ('http-user-agent', e.get('user_agent'))):
                    if value: attrs += ' %s="%s"' % (name, value.replace('"', ''))
                if url in official: attrs += ' ayesh-official="1"'; skipped['official'] += 1
                channels.append('#EXTINF:-1 %s,%s\n%s' % (attrs, (e['title'] or url.rsplit('/', 1)[-1]).replace('\n', ' '), url))
            elif kind == 'movie':
                mid = str(e.get('id') or 'm:' + hashlib.sha1(url.encode()).hexdigest()[:12])
                title = str(e['title'])
                y = str(e.get('year') or '')
                if y.isdigit() and y not in title: title += ' (%s)' % y
                m = {'id': mid, 'title': title, 'poster': e['image'] if https(e.get('image')) else None, 'url': url, 'genres': e.get('genres') or []}
                if e.get('license'): m['license'] = e['license']
                if e.get('source'): m['source'] = e['source']
                if (e.get('source') or '').endswith('/nasa'): title = m['title'] = tidy_nasa_title(title)
                if implausible_free(title, e.get('source')):
                    skipped['film_not_plausibly_free'] += 1; continue
                if not recent_enough(title):
                    skipped['film_before_%d_or_no_year' % MIN_YEAR] += 1; continue
                if subs: m['subtitles'] = subs
                movies.append(m)
            elif kind == 'episode':
                sid = str(e.get('series_id') or e.get('series_title') or 'series')
                if sid not in shows:
                    shows[sid] = {'id': sid, 'title': e.get('series_title') or sid, 'year': None, 'poster': None, 'genres': [], 'episodes': []}
                    kept_kind['series'] += 1
                ep = {'id': str(e.get('id') or hashlib.sha1(url.encode()).hexdigest()[:12]), 'title': e['title'], 'url': url}
                for k in ('season', 'episode'):
                    if e.get(k) not in (None, ''):
                        try: ep[k] = int(e[k])
                        except ValueError: pass
                if subs: ep['subtitles'] = subs
                shows[sid]['episodes'].append(ep)
        per_file[r] = dict(stat)

    series = [s for s in shows.values() if s['episodes']]
    skipped['series_before_%d_or_no_year' % MIN_YEAR] = sum(1 for s in series if not recent_enough(s['title'], s.get('year')))
    series = [s for s in series if recent_enough(s['title'], s.get('year'))]
    for s in series:
        if any('season' in e for e in s['episodes']):
            s['episodes'].sort(key=lambda e: (e.get('season', 0), e.get('episode', 0)))
    open(os.path.join(DIST, 'channels.m3u'), 'w', encoding='utf-8').write('#EXTM3U\n' + '\n'.join(channels) + '\n')
    json.dump({'_comment': 'Free films. Built by scripts/build_catalog.py from sources/ (see sources/sources_manifest.json).', 'movies': movies},
              open(os.path.join(DIST, 'movies.json'), 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    json.dump({'_comment': 'Free series. Built by scripts/build_catalog.py from sources/.', 'series': series},
              open(os.path.join(DIST, 'series.json'), 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    log = {'files_read': len(per_file), 'raw_by_kind': dict(raw_kind), 'raw_total': sum(raw_kind.values()),
           'after_exact_dedup_total': len(seen) + kept_kind['series'],
           'in_dist': {'live': len(channels), 'movie': len(movies), 'series': len(series), 'episode': sum(len(s['episodes']) for s in series)},
           'notes': dict(skipped), 'remote_lists': remote_log, 'per_file': per_file}
    json.dump(log, open(os.path.join(DIST, 'build_log.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    json.dump({'links': collected}, open(os.path.join(REPORTS, 'collected_links.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    if '--app' in argv:
        assets = os.path.join(ROOT, 'app', 'src', 'main', 'assets')
        shutil.copy(os.path.join(DIST, 'channels.m3u'), os.path.join(assets, 'fallback_ar.m3u'))
        shutil.copy(os.path.join(DIST, 'movies.json'), os.path.join(assets, 'movies.json'))
        shutil.copy(os.path.join(DIST, 'series.json'), os.path.join(assets, 'series.json'))
    if '--publish' in argv:
        published = os.path.join(ROOT, 'channels.m3u')
        old = open(published, encoding='utf-8').read().count('#EXTINF') if os.path.exists(published) else 0
        if len(channels) < old * 0.7: raise SystemExit('%d channels today, %d published. Not published.' % (len(channels), old))
        for name in ('channels.m3u', 'movies.json', 'series.json'):
            shutil.copy(os.path.join(DIST, name), os.path.join(ROOT, name))
        shutil.copy(os.path.join(DIST, 'channels.m3u'), os.path.join(ROOT, 'fallback_ar.m3u'))  # its first name, still linked
    print(json.dumps({k: v for k, v in log.items() if k != 'per_file'}, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main(sys.argv[1:])
