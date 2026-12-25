# ayesh-live99-catalog

Free channels and films, rebuilt every day at 03:00 UTC by GitHub Actions. The links never change:

- `https://raw.githubusercontent.com/VIP4111/ayesh-live99-catalog/main/channels.m3u`
- `https://raw.githubusercontent.com/VIP4111/ayesh-live99-catalog/main/movies.json`
- `https://raw.githubusercontent.com/VIP4111/ayesh-live99-catalog/main/series.json`

## Sources

- Channels: [iptv-org/iptv](https://github.com/iptv-org/iptv) and [iptv-org/database](https://github.com/iptv-org/database) (Unlicense), [Free-TV/IPTV](https://github.com/Free-TV/IPTV) (free-to-air channels). Channels removed from iptv-org at the rights holder's request are left out.
- Films: Internet Archive, only curated collections with a public domain or Creative Commons licence, produced from 2022 on. Each film keeps its `license` and `source`.

This repository hosts no video. It lists links that others publish.

## Build it yourself

```sh
python3 scripts/update_sources.py          # today's channel lists
python3 scripts/collect_ia.py --recent     # films and subtitles
python3 scripts/build_catalog.py --publish
```

Links are checked every Sunday; channels that did not answer carry `ayesh-status="dead"`.
A run whose lists come back much smaller than the day before is not published.
