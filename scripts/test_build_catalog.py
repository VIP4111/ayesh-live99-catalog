"""python3 scripts/test_build_catalog.py"""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_catalog as b, collect_ia as ia


class CatalogTest(unittest.TestCase):
    def test_feed_ids_repeat_across_channels(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, 'iptv-org', 'database'); os.makedirs(db)
            def table(name, text): open(os.path.join(db, name + '.csv'), 'w').write(text)
            table('feeds', 'channel,id,is_main,languages\nA.sa,HD,FALSE,eng\nA.sa,SD,TRUE,ara\nB.fr,SD,TRUE,fra\n')
            table('logos', 'channel,feed,in_use,format,url\nA.sa,,TRUE,SVG,https://x/a.svg\nA.sa,HD,TRUE,PNG,https://x/hd.png\nA.sa,,TRUE,PNG,https://x/a.png\n')
            table('channels', 'id,categories,is_nsfw\nA.sa,news,FALSE\nX.us,general,TRUE\n')
            table('blocklist', 'channel,reason\nGone.us,dmca\nY.us,nsfw\n')
            old, b.SRC = b.SRC, d
            try: t = b.load_database()
            finally: b.SRC = old
        lang = lambda i: b.by_feed(t['langs'], i)
        self.assertEqual([lang('A.sa@SD'), lang('B.fr@SD'), lang('A.sa@HD'), lang('A.sa')], [['ara'], ['fra'], ['eng'], ['ara']])
        self.assertEqual([b.by_feed(t['logos'], i) for i in ('A.sa@HD', 'A.sa@SD', 'B.fr@SD')], ['https://x/hd.png', 'https://x/a.png', None])
        self.assertEqual((t['adult'], t['removed']), ({'X.us', 'Y.us'}, {'Gone.us'}))

    def test_headers_from_attributes_and_vlc_lines(self):
        m3u = ('#EXTM3U\n#EXTINF:-1 tvg-id="A.sa@SD" http-referrer="https://r",A\nhttps://x/1\n'
               '#EXTINF:-1,B\n#EXTVLCOPT:http-user-agent=UA, x\nhttps://x/2\n#EXTINF:-1,C\nhttps://x/3\n')
        got = [(e['referrer'], e['user_agent'], e['needs_headers']) for e in b.read_m3u(m3u, 'x.m3u')]
        self.assertEqual(got, [('https://r', None, True), (None, 'UA, x', True), (None, None, False)])

    def test_year_and_licence_rules(self):
        self.assertTrue(b.recent_enough('Film 2024')); self.assertFalse(b.recent_enough('Film')); self.assertFalse(b.recent_enough('1999 to 2024'))
        self.assertTrue(b.implausible_free('No Other Land 2024', 'Internet Archive/moviesandfilms'))

    def test_subtitles(self):
        f = [{'name': 'a b.ar.srt'}, {'name': 'a.vtt'}, {'name': 'a.mp4'}]
        self.assertEqual(ia.subtitles('id', f, 'eng'), [{'url': 'https://archive.org/download/id/a%20b.ar.srt', 'lang': 'ar'},
                                                       {'url': 'https://archive.org/download/id/a.vtt', 'lang': 'en'}])


if __name__ == '__main__':
    unittest.main()
