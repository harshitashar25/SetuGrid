"""The public site: generated pages are current, every internal link resolves, and figures come from the result files."""
import json, os, re, unittest
from html.parser import HTMLParser

from website import build

DASH = build.OUT


class Links(HTMLParser):
    def __init__(self):
        super().__init__(); self.refs, self.ids, self.h1, self.imgs = [], set(), 0, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.refs += [a[k] for k in ("href", "src") if a.get(k)]
        if "id" in a: self.ids.add(a["id"])
        self.h1 += tag == "h1"
        if tag == "img": self.imgs.append(a)


def parse(path):
    p = Links()
    with open(path) as f: p.feed(f.read())
    return p


class WebsiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = build.build()
        cls.pages = [p for p in cls.files if p.endswith(".html")] + ["console/index.html"]

    def test_committed_pages_match_the_templates_and_results(self):
        for path, text in self.files.items():
            with open(os.path.join(DASH, path)) as f:
                self.assertEqual(f.read(), text, f"{path} is out of date: run python -m website.build")
            self.assertNotIn("{{", text.split("<script")[0] if path.endswith(".html") else "", path)

    def test_every_internal_link_and_anchor_resolves(self):
        for page in self.pages:
            for ref in parse(os.path.join(DASH, page)).refs:
                if re.match(r"(https?:|data:)", ref): continue
                url, _, frag = ref.partition("#")
                url = url.split("?")[0]
                full = os.path.normpath(os.path.join(DASH, url.lstrip("/") if url.startswith("/") else os.path.join(os.path.dirname(page), url))) if url else os.path.join(DASH, page)
                if os.path.isdir(full): full = os.path.join(full, "index.html")
                self.assertTrue(os.path.isfile(full), f"{page}: {ref}")
                if frag and full.endswith(".html") and "console" not in full:
                    self.assertIn(frag, parse(full).ids, f"{page}: {ref}")

    def test_pages_have_one_heading_a_title_and_image_text(self):
        titles = set()
        for path in (p for p in self.files if p.endswith(".html")):
            p = parse(os.path.join(DASH, path))
            self.assertEqual(p.h1, 1, path)
            self.assertTrue(all("alt" in i for i in p.imgs), path)
            titles.add(re.search("<title>(.*?)</title>", self.files[path])[1])
        self.assertEqual(len(titles), len([p for p in self.files if p.endswith(".html")]))

    def test_headline_figures_come_from_the_replay(self):
        with open(os.path.join(build.ROOT, "out", "replay.json")) as f: r = json.load(f)
        pct = abs(r["pooled"]["comparisons"]["SG_value_wear_vs_B0"]["unserved_kwh"]["pct"])
        for page in ("index.html", "evidence/index.html"):
            self.assertIn(f"<b>{pct:.0f}%</b>", self.files[page])

    def test_evidence_page_wording_still_matches_the_results(self):
        """The prose says SetuGrid loses clearly less value than the rules and critical services are a tie, also in the protective setting."""
        with open(os.path.join(build.ROOT, "out", "replay.json")) as f: p = json.load(f)["pooled"]["comparisons"]
        c, w, o = (p[k] for k in ("SG_value_wear_vs_B1_cautious", "SG_value_crit_vs_B1_cautious", "SG_value_wear_vs_B1_value"))
        self.assertLess(c["value_lost_rs"]["ci90"][1], 0); self.assertLess(c["tier_ess_kwh"]["ci90"][1], 0)
        self.assertTrue(c["crit_outage_min"]["ci90"][0] < 0 < c["crit_outage_min"]["ci90"][1])
        self.assertTrue(w["crit_outage_min"]["ci90"][0] < 0 < w["crit_outage_min"]["ci90"][1]); self.assertLess(w["value_lost_rs"]["ci90"][1], 0)
        self.assertTrue(o["value_lost_rs"]["ci90"][0] < 0 < o["value_lost_rs"]["ci90"][1])
        from setugrid.economics import ASSUMPTIONS
        self.assertEqual(build.CYCLE_LIFE, ASSUMPTIONS["cycle_life"])

    def test_what_if_answers_still_match_the_stress_study(self):
        """How it works says a history that is wrong either way costs value, and that one far too long does worse than simple rules."""
        with open(os.path.join(build.ROOT, "out", "stress.json")) as f: p = {k: v["value_lost_rs"] for k, v in json.load(f)["pooled"].items()}
        self.assertGreater(p["history_3x_too_short"], p["size_30"]); self.assertGreater(p["history_3x_too_long"], p["rules_1.0"])


if __name__ == "__main__":
    unittest.main()
