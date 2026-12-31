"""The website's outage simulator must make the same decisions as the Python controller."""
import json, os, shutil, subprocess, unittest
import numpy as np

from setugrid import island

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = json.load(open(os.path.join(ROOT, "out", "island_inputs.json")))


def cases():
    rng, out = np.random.default_rng(3), []
    for i in range(120):
        out.append(dict(site=list(D["sites"])[i % 6], start=int(rng.integers(96)), length=int(rng.integers(1, 97)), kwh=int(rng.choice([30, 45, 60, 90, 120])), soc=float(rng.choice([.1, .3, .6, .95])),
                        controller=["setugrid", "setugrid", "rules", "safe", "none"][i % 5], solar=bool(rng.integers(2)), weight=float(rng.choice([1, 1.5, 3]))))
    return out


def py(c):
    s = D["sites"][c["site"]]
    return island.run(s["day"], c["start"], c["length"], np.repeat(*np.array(s["cuts"]).T), c["kwh"], c["soc"], c["controller"], c["solar"], c["weight"])


class SimulatorTests(unittest.TestCase):
    def test_battery_and_power_limits_hold(self):
        for c in cases():
            if c["controller"] == "none":
                continue
            for r in py(c):
                self.assertTrue(0.1 * c["kwh"] - 1e-6 <= r["soc"] <= 0.95 * c["kwh"] + 1e-6)
                self.assertGreaterEqual(r["pv"], -1e-6)
                self.assertLessEqual(r["crit"] + r["ess"] + r["comf"] - r["pv"], max(30, c["kwh"] / 2) + 1e-6)
                if r["ess"] + r["comf"] > 1e-6:
                    self.assertEqual(r["crit_min"], 0, "critical services must come first")

    def test_energy_balance(self):
        for c in cases():
            if c["controller"] == "none":
                continue
            soc = max(c["kwh"] * c["soc"], 0.1 * c["kwh"])
            for r in py(c):
                b = r["crit"] + r["ess"] + r["comf"] - r["pv"]
                soc -= b * .25 / .975 if b > 0 else b * .25 * .975
                self.assertAlmostEqual(soc, r["soc"], places=6)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_browser_version_matches_python(self):
        js = """const S=require(process.argv[1]),D=require(process.argv[2]);let t='';process.stdin.on('data',d=>t+=d).on('end',()=>console.log(JSON.stringify(JSON.parse(t).map(c=>{
          const s=D.sites[c.site];return S.run(Object.assign({},c,{day:s.day,cuts:s.cuts,critFrac:D.crit_frac,share:D.lane_share,voll:D.voll}))}))))"""
        cs = cases()
        got = json.loads(subprocess.run(["node", "-e", js, os.path.join(ROOT, "dashboard", "assets", "island.js"), os.path.join(ROOT, "out", "island_inputs.json")], input=json.dumps(cs), capture_output=True, text=True, check=True).stdout)
        for c, js_rows in zip(cs, got):
            for a, b in zip(py(c), js_rows, strict=True):
                self.assertEqual(a["lanes"], b["lanes"], c)
                self.assertEqual(a["crit_min"], b["critMin"], c)
                for k, q in (("crit", "crit"), ("ess", "ess"), ("comf", "comf"), ("soc", "soc"), ("pv", "pv"), ("on_1h", "on1h")):
                    self.assertAlmostEqual(a[k], b[q], places=6, msg=f"{k} {c}")


if __name__ == "__main__":
    unittest.main()
