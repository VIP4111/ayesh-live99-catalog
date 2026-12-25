#!/usr/bin/env python3
"""Link check for the collected free sources. Probes every URL in reports/collected_links.json
(written by build_catalog.py) with HEAD, then a GET with Range: bytes=0-2047 when HEAD is refused,
and writes reports/health.json (and the same report as audit_report.json). Nothing is removed from any list.

class values: ok (2xx), redirect (3xx then 2xx), blocked (401/403/451), dead (404/410/5xx, timeout, DNS, TLS or connection error, other HTTP errors).

detailed status values: ok (2xx), redirect_ok (3xx then 2xx), not_found (404/410), geo_or_forbidden (403/451:
often geo-blocked, cannot be told apart from a plain refusal from one location), auth_required (401),
server_error (5xx), http_error (other code), timeout, dns_error, tls_error, connection_error.
flags: http_only (not HTTPS), needs_headers (the playlist publishes a Referer/User-Agent for the stream;
they are sent here, as the app sends them), web_page (YouTube/Twitch page, not a direct stream).
"""
import json, os, sys, time, socket, ssl, urllib.request, urllib.error, concurrent.futures as cf
from collections import Counter
from datetime import datetime, timezone

TIMEOUT = 10
UA = 'Mozilla/5.0 (Linux; Android 14) ayesh-live99-link-audit'

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None
opener = urllib.request.build_opener(NoRedirect)

HEADERS = {}            # url -> Referer / User-Agent published with it

def probe(url):
    r = _probe(url, 'HEAD')
    if r.get('final_code') in (400, 403, 405, 501) or r['status'] in ('connection_error', 'http_error'):
        g = _probe(url, 'GET')
        g['method'] = 'GET'
        return g
    r['method'] = 'HEAD'
    return r

def _probe(url, method):
    first, hops, cur = None, 0, url
    try:
        while True:
            req = urllib.request.Request(cur, method=method, headers={'User-Agent': UA, 'Range': 'bytes=0-2047', **HEADERS.get(url, {})})
            try:
                with opener.open(req, timeout=TIMEOUT) as r:
                    code = r.status
                    if method == 'GET': r.read(2048)
            except urllib.error.HTTPError as e:
                code = e.code
                if 300 <= code < 400 and e.headers.get('Location') and hops < 6:
                    first = first or code; hops += 1
                    cur = urllib.parse.urljoin(cur, e.headers['Location']); continue
            first = first or code
            if 200 <= code < 300: st = 'redirect_ok' if hops else 'ok'
            elif code in (404, 410): st = 'not_found'
            elif code in (403, 451): st = 'geo_or_forbidden'
            elif code == 401: st = 'auth_required'
            elif code >= 500: st = 'server_error'
            else: st = 'http_error'
            return {'status': st, 'http_code': first, 'final_code': code, 'final_url': cur if hops else None}
    except Exception as e:
        r = getattr(e, 'reason', e)
        if isinstance(r, (socket.timeout, TimeoutError)) or 'timed out' in str(e): st = 'timeout'
        elif isinstance(r, socket.gaierror): st = 'dns_error'
        elif isinstance(r, ssl.SSLError) or 'CERTIFICATE' in str(e).upper() or 'SSL' in str(e): st = 'tls_error'
        else: st = 'connection_error'
        return {'status': st, 'http_code': None, 'final_code': None, 'error': str(e)[:160]}

import urllib.parse
def flags_for(e):
    f = []
    u = e['url'].lower()
    if not u.startswith('https://'): f.append('http_only')
    if e.get('needs_headers'): f.append('needs_headers')
    if any(h in u for h in ('youtube.com/', 'youtu.be/', 'twitch.tv/')): f.append('web_page')
    return f

CLASS = {'ok': 'ok', 'redirect_ok': 'redirect', 'auth_required': 'blocked', 'geo_or_forbidden': 'blocked'}

def main(index_path, out_path):
    links = json.load(open(index_path, encoding='utf-8'))['links']
    links = [l for l in links if l.get('url')]
    for l in links:
        h = {k: v for k, v in (('Referer', l.get('referrer')), ('User-Agent', l.get('user_agent'))) if v and v.isascii()}
        if h: HEADERS.setdefault(l['url'], h)
    results = {}
    def run(urls, workers):
        with cf.ThreadPoolExecutor(workers) as ex:
            for n, (u, r) in enumerate(zip(urls, ex.map(probe, urls))):
                results[u] = r
                if n % 1000 == 0: print(n, len(urls), flush=True)
    t = time.time()
    archive = lambda u: '//archive.org/' in u
    run(sorted(set(l['url'] for l in links if not archive(l['url']))), 128)
    run(sorted(set(l['url'] for l in links if archive(l['url']))), 12)   # be gentle with archive.org
    items = []
    for l in links:
        r = results[l['url']]
        f = flags_for(l)
        cls = CLASS.get(r['status'], 'dead')
        items.append({'kind': l['kind'], 'file': l.get('file'), 'title': l.get('title'), 'url': l['url'],
                      'in_app': l.get('in_dist', False), 'app_note': l.get('note'), 'flags': f, 'class': cls, **r})
    def summary(kind):
        xs = [i for i in items if i['kind'] == kind]
        return {'total': len(xs), 'in_app': sum(i['in_app'] for i in xs),
                'by_class': dict(Counter(i['class'] for i in xs).most_common()),
                'by_status': dict(Counter(i['status'] for i in xs).most_common()),
                'by_flag': dict(Counter(f for i in xs for f in i['flags']).most_common())}
    report = {'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
              'probe': 'HEAD, then GET Range bytes=0-2047 if HEAD is refused; %ss timeout; redirects followed (max 6). Run from a GitHub Actions runner, so geo results reflect that location.' % TIMEOUT,
              'policy': 'Report only. No item was removed from any list because of this check.',
              'headers_sent': True,
              'duration_s': round(time.time() - t),
              'summary': {k: summary(k) for k in sorted(set(i['kind'] for i in items))},
              'items': items}
    for p in [out_path] + ([os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'audit_report.json')] if '--audit-copy' in sys.argv else []):
        json.dump(report, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    if '--status' in sys.argv:      # short form read by build_catalog.py: only the links that did not work
        json.dump({i['url']: i['class'] for i in items if i['class'] in ('dead', 'blocked')},
                  open(os.path.join(os.path.dirname(out_path), 'status.json'), 'w', encoding='utf-8'), indent=0)
    print(json.dumps(report['summary'], indent=1, ensure_ascii=False))

if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    main(args[0] if args else 'reports/collected_links.json', args[1] if len(args) > 1 else 'reports/health.json')
