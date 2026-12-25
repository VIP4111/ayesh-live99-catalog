#!/usr/bin/env python3
"""Collect openly licensed films from extra Internet Archive collections.

Only items whose licenseurl is public domain or Creative Commons are taken, and
'*_unsorted' community uploads are skipped (license not curated). Writes
sources/internet-archive/extra_movies.json (app movie format) and
extra_raw.json (metadata kept for audit). Items already in movies.json are skipped.

--recent (the daily update) looks only at items added since 2022 in the curated sets, keeps the titles
that pass the owner's year rule, and writes them with their subtitle files to recent_movies.json.
If the search returns far fewer films than the last run, the old file is kept and the script fails.
"""
import concurrent.futures as cf, json, os, re, sys, time, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_catalog import MIN_YEAR, recent_enough, tidy_nasa_title

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'sources', 'internet-archive')
# name -> (query, fixed license or None to require licenseurl, genres)
LIC = 'licenseurl:(*publicdomain* OR *creativecommons*)'
GOV = 'https://creativecommons.org/publicdomain/mark/1.0/'  # US federal works: 17 U.S.C. 105
SETS = {
    'moviesandfilms': ('collection:moviesandfilms AND mediatype:movies AND ' + LIC, None, []),
    'prelinger': ('collection:prelinger AND mediatype:movies AND ' + LIC, None, ['وثائقي', 'أرشيف وتاريخ']),
    'ephemera': ('collection:ephemera AND mediatype:movies AND ' + LIC, None, ['وثائقي', 'أرشيف وتاريخ']),
    'short_films': ('collection:short_films AND mediatype:movies AND ' + LIC, None, ['أفلام قصيرة']),
    'classic_cartoons': ('collection:classic_cartoons AND mediatype:movies AND ' + LIC, None, ['رسوم متحركة']),
    'vintage_cartoons': ('collection:vintage_cartoons AND mediatype:movies AND ' + LIC, None, ['رسوم متحركة']),
    'nasa': ('collection:nasa AND mediatype:movies', GOV, ['وثائقي', 'فضاء وناسا']),
    'FedFlix': ('collection:FedFlix AND mediatype:movies', GOV, ['وثائقي', 'أرشيف وتاريخ']),
    'blender': ('creator:"Blender Foundation" AND mediatype:movies AND ' + LIC, None, ['رسوم متحركة', 'أفلام مفتوحة']),
}
RECENT = '--recent' in sys.argv
# Vetted sets only (CURATED_SOURCES in build_catalog.py): an uploader's own "CC" mark on a modern film proves nothing
RECENT_SETS = ['prelinger', 'ephemera', 'vintage_cartoons', 'nasa', 'FedFlix', 'blender']
COLLECTIONS = RECENT_SETS if RECENT else [a for a in sys.argv[1:] if not a.startswith('-')] or list(SETS)[:6]
OUTNAME = next((a[6:] for a in sys.argv[1:] if a.startswith('--out=')), 'extra')
UA = {'User-Agent': 'ayesh-live99-catalog/1.0 (open-catalog builder)'}

def text(v): return v[0] if isinstance(v, list) and v else v

def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.load(r)
        except Exception:
            if i == tries - 1: raise
            time.sleep(2 * (i + 1))

def search(coll):
    q = SETS[coll][0]
    if RECENT: q += ' AND addeddate:[%d-01-01 TO 2100-01-01]' % MIN_YEAR
    fields = ['identifier', 'title', 'year', 'licenseurl', 'collection', 'subject', 'language']
    out, cursor = [], None
    while True:
        params = {'q': q, 'fields': ','.join(fields), 'count': 5000}
        if cursor: params['cursor'] = cursor
        d = get('https://archive.org/services/search/v1/scrape?' + urllib.parse.urlencode(params))
        out += d.get('items', [])
        cursor = d.get('cursor')
        if not cursor: return out

LANGS = {'ar': 'ar', 'ara': 'ar', 'arabic': 'ar', 'en': 'en', 'eng': 'en', 'english': 'en',
         'fr': 'fr', 'fra': 'fr', 'fre': 'fr', 'french': 'fr'}

def subtitles(ident, files, language):
    """SRT/VTT files of the item. Language: from the file name ("film.ar.srt"), else the item's own."""
    out = []
    for f in files:
        name = f.get('name', '')
        if not name.lower().endswith(('.srt', '.vtt')): continue
        lang = next((LANGS[t] for t in reversed(re.split(r'[._ -]+', name.lower())[:-1]) if t in LANGS), None)
        lang = lang or LANGS.get(str(language[0] if isinstance(language, list) and language else language or '').lower())
        s = {'url': 'https://archive.org/download/%s/%s' % (ident, urllib.parse.quote(name))}
        if lang: s['lang'] = lang
        out.append(s)
    return out

def best_file(ident, language=None):
    d = get('https://archive.org/metadata/%s/files' % urllib.parse.quote(ident))
    files = d.get('result', [])
    mp4 = [f for f in files if f.get('name', '').lower().endswith('.mp4')]
    if not mp4: return None, []
    # prefer the derivative h.264 (smaller), else the largest original mp4
    mp4.sort(key=lambda f: (f.get('format') not in ('h.264', 'h.264 IA', '512Kb MPEG4'), -int(f.get('size') or 0)))
    return mp4[0]['name'], subtitles(ident, files, language)

def main():
    have = set()
    p = os.path.join(OUT, 'movies.json')
    if os.path.exists(p) and not RECENT:
        d = json.load(open(p, encoding='utf-8')); d = d['movies'] if isinstance(d, dict) else d; have = {m['id'] for m in d}
    items = {}
    for c in COLLECTIONS:
        got = search(c); print(c, len(got), file=sys.stderr)
        for it in got:
            it['_set'] = c
            cols = it.get('collection') or []
            cols = cols if isinstance(cols, list) else [cols]
            if any(str(x).endswith('_unsorted') for x in cols) or 'opensource_movies' in cols: continue
            if 'ia:' + it['identifier'] in have: continue
            if RECENT and not recent_enough(tidy_nasa_title(text(it.get('title')) or it['identifier'])): continue
            items.setdefault(it['identifier'], it)
    print('new candidates', len(items), file=sys.stderr)
    raw, movies = [], []
    def work(it):
        # NASA publishes in English and rarely fills the language field
        try: return it, best_file(it['identifier'], it.get('language') or ('eng' if it['_set'] == 'nasa' else None))
        except Exception as e: return it, (None, [])
    with cf.ThreadPoolExecutor(16) as ex:
        for n, (it, (f, subs)) in enumerate(ex.map(work, items.values())):
            if n % 500 == 0: print('files', n, file=sys.stderr)
            it['file'] = f; raw.append(it)
            if not f: continue
            ident = it['identifier']
            title = text(it.get('title')) or ident
            # Internet Archive's year is often the upload year, so it is kept apart
            # (ia_year) and never written into the title.
            lic = it.get('licenseurl'); lic = lic[0] if isinstance(lic, list) else lic
            q, fixed, genres = SETS[it['_set']]
            lic = lic or fixed
            if not lic: continue
            movies.append({'id': 'ia:' + ident, 'title': title,
                           'poster': 'https://archive.org/services/img/' + ident,
                           'url': 'https://archive.org/download/%s/%s' % (ident, urllib.parse.quote(f)),
                           'ia_year': str(it.get('year') or ''), 'genres': genres, 'license': lic, 'source': 'Internet Archive/' + it['_set']})
            if subs: movies[-1]['subtitles'] = subs
    if RECENT:
        path = os.path.join(OUT, 'recent_movies.json')
        old = len(json.load(open(path, encoding='utf-8'))) if os.path.exists(path) else 0
        if not movies or len(movies) < old * 0.7: raise SystemExit('recent films: %d today, %d before. Nothing was changed.' % (len(movies), old))
        movies.sort(key=lambda m: m['id'])
        os.makedirs(OUT, exist_ok=True)
        json.dump(movies, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
        print('recent films', len(movies), 'with subtitles', sum('subtitles' in m for m in movies), file=sys.stderr)
        return
    json.dump(raw, open(os.path.join(OUT, OUTNAME + '_raw.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    json.dump(movies, open(os.path.join(OUT, OUTNAME + '_movies.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    print('playable', len(movies), file=sys.stderr)

if __name__ == '__main__':
    main()
