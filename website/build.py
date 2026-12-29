"""Build the public website into dashboard/ from website/pages/*.html.

    python -m website.build

Every figure on the site is a {{placeholder}} filled from out/replay.json, out/ac_validation.json, out/stress.json or results.json (written from
out/evaluation.json), so no result is typed by hand. The generated pages are committed: hosting them needs no build step and no backend.
"""
import json, os, re

from website import scene

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGES, OUT = os.path.join(ROOT, "website", "pages"), os.path.join(ROOT, "dashboard")
REPO = "https://github.com/harshitashar25/SetuGrid"

# slug, menu label, one-line description. "" is the home page.
SOLUTION = [("solution", "Our solution", "What SetuGrid is and who gets power first"), ("how-it-works", "How it works", "The control loop, a real cut replayed, and what happens when parts fail"),
            ("capabilities", "Capabilities", "What the software does today, and what is still a design"), ("impact", "Where it helps", "Clinics, water supply, homes, shops and the DISCOM")]
RESULTS = [("simulator", "Outage simulator", "Cut the power yourself and watch the controller respond"), ("evidence", "Evidence", "Six Indian sites replayed on measured power cuts"), ("costs", "Costs and funding", "What it costs, who could pay, and when it is worth it")]
CYCLE_LIFE = 6000                                        # setugrid.economics.ASSUMPTIONS["cycle_life"]; the builder itself needs no numpy
MARK = ('<svg width="38" height="38" viewBox="0 0 38 38" aria-hidden="true"><rect width="38" height="38" rx="7" fill="#0b7c77"/><path d="M5 27c5-15 23-15 28 0" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"/>'
        '<path d="M4 27h30M12 19.5V27M19 16.5V27M26 19.5V27" stroke="#fff" stroke-width="2" stroke-linecap="round"/><circle cx="19" cy="9" r="2.6" fill="#ffd27a"/></svg>')


def load(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return json.load(f)


def signed(x, nd=0):
    return "about 0%" if round(abs(x), nd) == 0 else f"{'+' if x > 0 else '−'}{abs(x):.{nd}f}%"


def tag(kind):
    text = dict(REAL=("real", "MEASURED"), SIM=("sim", "SIMULATED"), ASM=("asm", "ASSUMED"))[kind]
    return f'<span class="tag {text[0]}">{text[1]}</span>'


def words(n):
    return "none one two three four five six".split()[n]


def heat(sites):
    """Minutes without supply per day, by hour of day and site."""
    ramp = ["#f3f7f9", "#f6dccf", "#eeb6a2", "#de8574", "#c4524a", "#96231d"]
    step = lambda m: 0 if m < .5 else 1 if m < 1.5 else 2 if m < 4 else 3 if m < 8 else 4 if m < 16 else 5
    o = ['<div class="heat" role="img" aria-label="Average minutes without supply in each hour of the day at six sites. All six lose more supply around midday than late at night.">', '<span class="h">Site</span>']
    o += [f'<span class="h">{h:02d}</span>' if h % 3 == 0 else '<span></span>' for h in range(24)] + ['<span class="h t">min / day</span>']
    for s in sites:
        o.append(f'<span>{s["name"].split(", ")[-1]}</span>' + "".join(f'<span class="c" style="background:{ramp[step(m)]}" title="{h:02d}:00, {m:.1f} min"></span>' for h, m in enumerate(s["supply"]["outage_min_by_hour"])) + f'<span class="t num">{s["supply"]["outage_min_per_day"]:.0f}</span>')
    key = "".join(f'<span><i class="fill" style="background:{c};opacity:1"></i>{t}</span>' for c, t in zip(ramp, ["under 0.5", "0.5 to 1.5", "1.5 to 4", "4 to 8", "8 to 16", "over 16 minutes lost in that hour"]))
    return f'<div style="overflow-x:auto">{"".join(o)}</div></div><div class="legend" style="margin-top:16px">{key}</div>'


def hourbars(s):
    """Static bar chart of minutes lost in each hour, with the solar hours picked out."""
    m, top = s["supply"]["outage_min_by_hour"], 35
    y = lambda v: 250 - v / top * 210
    o = [f'<svg viewBox="0 0 620 285" style="display:block;width:100%" role="img" aria-label="Minutes without supply by hour of day at {s["name"]}, highest around breakfast time and mid afternoon"><rect x="{40 + 9 * 24}" y="22" width="{7 * 24}" height="228" fill="#fdf3dc"/><text x="{40 + 12.5 * 24}" y="17" text-anchor="middle" font-size="13" font-weight="600" fill="#7a5200">solar hours</text>']
    o += [f'<path d="M40 {y(v):.0f}H616" stroke="#d3dee5"/><text x="32" y="{y(v) + 4:.0f}" text-anchor="end" font-size="13" fill="#4c606e">{v}</text>' for v in (0, 10, 20, 30)]
    o += [f'<rect x="{43 + h * 24}" y="{y(v):.1f}" width="18" height="{250 - y(v):.1f}" fill="{"#d08a00" if 9 <= h < 16 else "#0f2f4a"}"/>' for h, v in enumerate(m)]
    o += [f'<text x="{40 + h * 24}" y="270" text-anchor="middle" font-size="13" fill="#4c606e">{h:02d}:00</text>' for h in range(0, 24, 4)]
    return "".join(o) + "</svg>"


def sustainability_facts(st):
    """Battery life and CO2 as text, from out/stress.json."""
    meta, carbon, life = st["meta"], st["carbon"].values(), st["replay_at_cycle_life"].values()
    def span(xs, nd=1):
        if max(abs(x) for x in xs) < 1.0:                                # under a kilogram a year: say so plainly
            return "none"
        return f"{min(xs) / 1000:+.{nd}f} to {max(xs) / 1000:+.{nd}f}".replace("-", "−")
    ef = meta["grid_ef"]
    short = {k: v for k, v in st["replay_at_cycle_life"].items() if v["low"]["life_y"] < 10}
    return dict(
        n_short=words(len(short)), short_names=" and ".join(st["sizing"][k]["name"].split(", ")[0] for k in short) or "none",
        short_life=f"{min((v['low']['life_y'] for v in short.values()), default=10):.0f} to {max((v['high']['life_y'] for v in short.values()), default=10):.0f}",
        lfp_lo=f"{meta['lfp_cycle_life']['low']:,}", lfp_hi=f"{meta['lfp_cycle_life']['high']:,}", dod=f"{100 * meta['rated_dod']:.0f}",
        grid_ef=f"{ef['kg_per_kwh']:.3f}", grid_ef_ref=f"{ef['source']}, version {ef['version']}, {ef['published']}, {ef['year']}", diesel_ef=f"{meta['diesel_kg_per_kwh']:.2f}",
        co2_cut_solar=span([c["cuts"]["kg_net_solar"] for c in carbon]), co2_cut_grid=span([c["cuts"]["kg_net_grid"] for c in carbon]),
        co2_shift=span([c["kg_shift"]["central"] for c in carbon], 2), shift_note=shift_note(st),
        co2_other=span([c["kg_other_discharge"] for c in carbon], 2), co2_net=span([c["kg_net"]["central"] for c in carbon]))


def comparison_facts(rp, extra, loaded):
    """The LP against the value rule (B1_value) on the test weeks, the confirmation weeks and the synthetic busier feeder."""
    def one(r):
        rows, diff = r["ablation"]["rows"], r["ablation"]["differences"]["SG_value_wear"]
        return diff["verdict"], -100 * diff["value_lost_rs"]["diff"] / rows["B1_value"]["value_lost_rs"], 100 * (1 - rows["SG_value_wear"]["energy_cost_rs"] / rows["B1_value"]["energy_cost_rs"])
    said = lambda v, gain: {"beats": f"was ahead by {gain:.1f}%", "ties": "could not be told apart from it", "loses": f"was behind by {-gain:.1f}%"}[v]
    cal = rp["risk_calibration"]
    mean = lambda key: sum(cal[f"p{q}"][key] for q in (50, 80, 90)) / 3
    out = dict(pin_mean=f"{mean('pinball'):.1f}", pinn_mean=f"{mean('naive_pinball'):.1f}")
    for name, r in (("test", rp), ("extra", extra), ("busy", loaded)):
        verdict, gain, saving = one(r)
        out[f"lp_{name}"], out[f"lp_{name}_saving"] = said(verdict, gain), f"{saving:.0f}%"
    return out


def shift_note(st):
    """What the evening-shift row means, said for whichever case the results show."""
    carbon = st["carbon"].values()
    if max(c["shifted_kwh_yr"] for c in carbon) < 1.0:
        return ("At these six sites the battery discharged only during cuts, so it moved no solar energy to the evening. "
                "Shifting pump load to cheaper hours is not counted here.")
    values = [v / 1000 for c in carbon for v in c["kg_shift"].values()]
    return (f"The evening row uses assumed hourly factors, not CEA figures; across our low, central and high cases it runs from "
            f"{min(values):+.2f} to {max(values):+.2f} tonnes.".replace("-", "−"))


def stress_table(st):
    """Benefit / cost at 30 kWh for each site with one assumption changed at a time (setugrid.stress)."""
    life = lambda case: lambda k: st["bcr_30kwh_at_cycle_life"][k][case]["bcr"]
    cols = [("Life set by cycling, 3,000 cycles", life("low")), ("Life set by cycling, 4,000 cycles", life("high")),
            ("Battery lasts 10 years", lambda k: st["sizing"][k]["options"][0]["bcr"]), ("10 years, out of service 10% of the time", lambda k: st["bcr_30kwh_by_availability"][k]["0.9"]), ("Battery lasts 5 years", lambda k: st["bcr_30kwh_by_battery_life"][k]["5"]),
            ("10 years, demand 25% lower", lambda k: st["bcr_30kwh_by_demand"][k]["0.75"]), ("10 years, demand 25% higher", lambda k: st["bcr_30kwh_by_demand"][k]["1.25"])]
    rows = "".join(f'<tr><td>{st["sizing"][k]["name"].split(", ")[-1]}</td>' + "".join(f'<td class="r num">{fn(k):.2f}</td>' for _, fn in cols) + "</tr>" for k in sorted(st["sizing"], key=lambda k: -cols[0][1](k)))
    return "<table><thead><tr><th>Site</th>" + "".join(f'<th class="r">{n}</th>' for n, _ in cols) + f"</tr></thead><tbody>{rows}</tbody></table>"


def facts():
    batch = bundle()
    rp, res, ac = load("out", "replay.json"), load("results.json"), load("out", "ac_validation.json")
    m, c, sites = rp["pooled"]["configs"], rp["pooled"]["comparisons"], sorted(rp["sites"].values(), key=lambda s: -s["supply"]["outage_min_per_day"])
    sg, rules = c["SG_value_wear_vs_B0"], c["SG_value_wear_vs_B1_cautious"]
    worst, q, cost, a, p3, cal = sites[0], sites[0]["supply"], rp["cost"]["SG_value_wear"], rp["cost"]["assumptions"], res["phase3_control_loop"], rp["risk_calibration"]
    tiers = [s["recommendation"]["tier"] for s in sites]
    ci = lambda x: f"{min(abs(v) for v in x['ci90']):.0f} to {max(abs(v) for v in x['ci90']):.0f}%"
    solar = [s["supply"]["share_outage_09_16_pct"] for s in sites]
    f = dict(
        days=rp["meta"]["n_site_days"], unserved=f"{abs(sg['unserved_kwh']['pct']):.0f}%", unserved_ci=ci(sg["unserved_kwh"]), crit0=f"{m['B0']['crit_outage_min']:.0f}", crit1=f"{m['SG_value_wear']['crit_outage_min']:.0f}",
        nosolar=f"{abs(c['SG_before_vs_B0']['unserved_kwh']['pct']):.0f}%", island_kwh=f"{m['SG_value_wear']['pv_island_kwh']:.1f}", solar_lo=f"{min(solar):.0f}", solar_hi=f"{max(solar):.0f}",
        w_name=worst["name"], w_state=worst["state"], w_min=f"{q['outage_min_per_day']:.0f}", w_hours=f"{q['outage_min_per_day'] / 60:.1f}", w_cuts=f"{q['interruptions_per_day']:.0f}", w_solar=f"{q['share_outage_09_16_pct']:.0f}", w_low=f"{q['low_voltage_evening_pct']:.0f}", w_long=f"{q['longest_interruption_h']:.0f}", w_median=f"{q['median_interruption_min']:.0f}",
        best_min=f"{sites[-1]['supply']['outage_min_per_day']:.0f}", best_name=sites[-1]["name"], n_deploy=words(tiers.count("Deploy")), n_pilot=words(tiers.count("Pilot")), n_monitor=words(tiers.count("Monitor")),
        r_un=signed(rules["unserved_kwh"]["pct"]), r_crit=signed(rules["crit_outage_min"]["pct"]), r_ess=signed(rules["tier_ess_kwh"]["pct"]), r_val=signed(rules["value_lost_rs"]["pct"], 1), r_val_ci=" to ".join(signed(v) for v in rules["value_lost_rs"]["ci90"]),
        r_val_abs=f"{abs(rules['value_lost_rs']['pct']):.0f}%", c_crit=f"{abs(c['SG_value_crit_vs_B1_cautious']['crit_outage_min']['pct']):.0f}%", c_val=f"{abs(c['SG_value_crit_vs_B1_cautious']['value_lost_rs']['pct']):.0f}%",
        rules_un=f"{abs(c['B1_cautious_vs_B0']['unserved_kwh']['pct']):.0f}%" if "B1_cautious_vs_B0" in c else f"{100 * (1 - m['B1_cautious']['unserved_kwh'] / m['B0']['unserved_kwh']):.0f}%",
        rules_crit=f"{m['B1_cautious']['crit_outage_min']:.0f}", p90=f"{100 * cal['p90']['coverage']:.0f}", p90n=f"{100 * cal['p90']['naive_coverage']:.0f}", pin=f"{cal['p90']['pinball']:.1f}", pinn=f"{cal['p90']['naive_pinball']:.1f}",
        sol_mae=f"{rp['solar_forecast_mae_kw']['model']:.1f}", sol_per=f"{rp['solar_forecast_mae_kw']['persistence']:.1f}", solve=f"{p3['lp']['mean_solve_ms']:.0f}", ac_err=f"{ac['max_abs_vmin_error_pu']:.3f}", ac_n=ac["n_cases"],
        capex=f"{cost['capex_rs'] / 1e5:.1f}", per_m=f"{cost['rs_per_connection_month_gross']:.0f}", per_g=f"{cost['rs_per_connection_month_with_grant']:.0f}", kit=f"{a['islanding_kit_rs'] / 1e5:.0f}",
        heat=heat(sites), hourbars=hourbars(worst), syn30=f"{abs(batch['main_matrix']['SG_30_vs_B0']):.0f}%", syn90=f"{abs(batch['main_matrix']['SG_90_vs_B0']):.0f}%", scene=scene.svg("", 'role="img" aria-label="Illustration of a neighbourhood at dusk: grid line, transfer switch, shared battery, clinic, water tower, anganwadi and homes" id="hero-scene"'),
        repo=REPO, REAL=tag("REAL"), SIM=tag("SIM"), ASM=tag("ASM"), caveats="".join(f"<li>{x}</li>" for x in rp["meta"]["caveats"]))
    st = load("out", "stress.json")
    base, pc = st["pooled"]["size_30"], lambda k: signed(100 * (st["pooled"][k]["value_lost_rs"] / st["pooled"]["size_30"]["value_lost_rs"] - 1), 1)
    f.update(h_short=pc("history_3x_too_short").lstrip("+"), h_long=pc("history_3x_too_long").lstrip("+"), crit_kw=f"{st['crit_peak_kw']:.0f}", hold_h=f"{st['priority_hold_h']:.0f}", stress_table=stress_table(st),
             **sustainability_facts(st), **comparison_facts(rp, load("out", "replay_extra.json"), load("out", "replay_load1.4.json")))
    data = dict(life=st["replay_at_cycle_life"], replay=rp, ac=ac, econ=dict(sizes=batch['sizes'], assumptions=res["assumptions"], feeder={k: res["feeder"][k] for k in ("n_households", "n_shops")}))
    return f, data


def bundle():
    """The batch results as the console bundle carries them (setugrid.export)."""
    with open(os.path.join(OUT, "data.js"), encoding="utf-8") as f:
        s = f.read()
    return json.loads(s[s.index("{"):s.rindex("}") + 1])


def crop(root, x, y, w, h):
    return f"{root}assets/scene.svg#svgView(viewBox({x},{y},{w},{h}))"


def header(slug, root):
    def item(p):
        cur = ' aria-current="page"' if p[0] == slug else ""
        return f'<a href="{root}{p[0]}/"{cur}><b>{p[1]}</b><span>{p[2]}</span></a>'

    def link(s, label):
        return f'<li><a href="{root}{s}/"' + (' class="cur" aria-current="page"' if s == slug else "") + f">{label}</a></li>"

    def group(label, items):
        cur = ' class="cur"' if slug in [i[0] for i in items] else ""
        return f'<li><button type="button" aria-expanded="false"{cur}>{label}</button><div class="drop">{"".join(item(i) for i in items)}</div></li>'

    return f"""<a class="skip" href="#main">Skip to content</a>
<div class="util"><div class="wrap"><span>Working software prototype. Field equipment is simulated.</span><a href="{REPO}">Source code</a></div></div>
<header class="top"><div class="wrap"><a class="logo" href="{root}" aria-label="SetuGrid home">{MARK}SetuGrid</a>
<button type="button" class="burger" aria-expanded="false" aria-controls="nav">Menu</button>
<ul class="nav" id="nav">{link("problem", "The problem")}{group("Solution", SOLUTION)}{group("Results", RESULTS)}{link("platform", "The console")}{link("about", "About")}<li class="only-m"><a href="{root}console/?demo=1">Open the live demo</a></li></ul>
<a class="btn pri" href="{root}console/?demo=1">Open the live demo</a></div></header>"""


def footer(root):
    li = lambda items: "".join(f'<li><a href="{root}{s}/">{t}</a></li>' for s, t, *_ in items)
    return f"""<footer class="foot"><div class="wrap"><div class="cols">
<div><a class="logo" href="{root}">{MARK}SetuGrid</a><p>A shared neighbourhood battery and control system that keeps essential services powered through cuts. <i>Setu</i> means bridge.</p></div>
<div><h4>Solution</h4><ul>{li([("problem", "The problem")] + SOLUTION)}</ul></div>
<div><h4>Results</h4><ul>{li(RESULTS)}</ul></div>
<div><h4>Explore</h4><ul>{li([("platform", "The console"), ("about", "About and status")])}<li><a href="{root}console/?demo=1">Live demo</a></li><li><a href="{REPO}">Source code</a></li></ul></div></div>
<div class="legal"><p>SetuGrid is a prototype built for the Yuva Yodha Energy Tech Hackathon 2026. It is not connected to any DISCOM or field hardware. Supply data: Prayas (Energy Group), Electricity Supply Monitoring Initiative, for non-commercial and research use. Weather data: NASA Langley Research Center POWER project.</p></div></div></footer>"""


def page_header(meta, root):
    art = meta.get("art")
    pic = f'<div class="art" style="background-image:url(\'{crop(root, *art)}\')"></div>' if art else ""
    crumbs = "".join(f'<a href="{root}{s}/">{t}</a><span>/</span>' for s, t in meta.get("crumbs", []))
    return f"""<div class="ph{' pic' if art else ''}">{pic}<div class="wrap"><nav class="crumbs" aria-label="Breadcrumb"><a href="{root}">Home</a><span>/</span>{crumbs}{meta['crumb']}</nav>
<h1>{meta['h1']}</h1><p class="lead">{meta['lead']}</p></div><svg class="arch" viewBox="0 0 1200 64" preserveAspectRatio="none" aria-hidden="true"><path d="M0 64 C260 6 940 6 1200 64z" fill="#fff"/></svg></div>"""


def next_link(meta, root):
    if "next" not in meta:
        return ""
    slug, title = meta["next"]
    return f'<nav class="next" aria-label="Next page"><a class="wrap" href="{root}{slug}/"><div><span>Next</span><b>{title}</b></div><svg width="54" height="24" viewBox="0 0 54 24" aria-hidden="true"><path d="M1 12h50M41 2l10 10-10 10" fill="none" stroke="#07605c" stroke-width="2.5"/></svg></a></nav>'


def render(name, facts_):
    """name is the page file without .html; returns (path under dashboard/, html)."""
    with open(os.path.join(PAGES, name + ".html"), encoding="utf-8") as fh:
        src = fh.read()
    head, body = src.split("\n---\n", 1)
    meta = json.loads(head)
    slug = "" if name == "home" else name
    root = "/" if name == "404" else "../" if slug else "./"
    if "h1" in meta:
        body = page_header(meta, root) + body
    body = re.sub(r"\{\{crop ([\d ]+)\}\}", lambda g: crop(root, *g[1].split()), body)
    scripts = "".join(f'<script src="{root}assets/{s}" defer></script>' for s in meta.get("scripts", []) + ["site.js"])
    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{meta['title']}</title><meta name="description" content="{meta['desc']}">
<meta property="og:title" content="{meta['title']}"><meta property="og:description" content="{meta['desc']}"><meta property="og:type" content="website"><meta name="theme-color" content="#0f2f4a">
<link rel="icon" href="{root}assets/icon.svg" type="image/svg+xml"><link rel="stylesheet" href="{root}assets/site.css">
</head>
<body>
{header(slug, root)}
<main id="main">
{body.strip()}
{next_link(meta, root)}
</main>
{footer(root)}
{scripts}
</body>
</html>
"""
    vals = dict(facts_, root=root)
    html = re.sub(r"\{\{(\w+)\}\}", lambda g: str(vals[g[1]]), html)
    return ("404.html" if name == "404" else os.path.join(slug, "index.html")), html


def build():
    """All generated files as {path under dashboard/: text}."""
    f, data = facts()
    files = dict(render(n[:-5], f) for n in sorted(os.listdir(PAGES)) if n.endswith(".html"))
    files["assets/scene.svg"] = scene.still()
    files["assets/icon.svg"] = MARK.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ') + "\n"
    isl = load("out", "island_inputs.json")
    files["assets/simulator.json"] = json.dumps(dict(isl, sizing=load("out", "stress.json")["sizing"]), separators=(",", ":"), ensure_ascii=False) + "\n"
    files["assets/results.json"] = json.dumps(data, separators=(",", ":"), ensure_ascii=False) + "\n"
    return files


if __name__ == "__main__":
    for path, text in build().items():
        full = os.path.join(OUT, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"{len(text) // 1024:5d} KB  dashboard/{path}")
