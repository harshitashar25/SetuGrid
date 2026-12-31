"""The SetuGrid neighbourhood illustration (dusk). One drawing, used live in the home page hero (grid on / grid fails)
and as a still, cropped to a subject, on the other pages. It is an illustration, not data."""
W, H, G = 1600, 520, 420                                   # width, height, ground line

CSS = """
.sc-lit{fill:#ffd27a;transition:fill .6s}.sc-dark .sc-lit{fill:#24405c}
.sc-grid{stroke:#7fb0c9;stroke-width:3;fill:none;transition:stroke .5s}.sc-cut .sc-grid{stroke:#5d6b78;stroke-dasharray:6 9}
.sc-pri{stroke:#38c2b6;stroke-width:5;fill:none}.sc-ord{stroke:#7fb0c9;stroke-width:4;fill:none;transition:stroke .5s}
.sc-flow{stroke:#fff;stroke-width:5;stroke-dasharray:3 34;stroke-linecap:round;fill:none;opacity:.85;animation:sc-run 1.6s linear infinite}
.sc-cut .sc-from-grid{display:none}.sc-from-batt{display:none}.sc-cut .sc-from-batt{display:inline}
.sc-blade{stroke:#38c2b6;stroke-width:5;stroke-linecap:round;transition:transform .45s;transform-origin:506px 452px}.sc-cut .sc-blade{stroke:#ff9d8f;transform:rotate(-38deg)}
.sc-cut .sc-l1,.sc-cut .sc-l3{animation:sc-turn 10s steps(1) infinite}.sc-cut .sc-l2{animation:sc-turn 10s steps(1) infinite;animation-delay:-5s}
@keyframes sc-run{to{stroke-dashoffset:-37}}
@keyframes sc-turn{0%{fill:#24405c}50%{fill:#ffd27a}}
@media (prefers-reduced-motion:reduce){.sc-flow{animation:none}.sc-cut .sc-l1,.sc-cut .sc-l3{animation:none;fill:#24405c}.sc-cut .sc-l2{animation:none}}
"""


def rect(x, y, w, h, fill, extra=""):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" {extra}/>'


def win(x, y, lane, w=15, h=17):
    return f'<rect class="sc-lit {lane}" x="{x}" y="{y}" width="{w}" height="{h}" rx="1"/>'


def pv(x, y, n):
    """Tilted rooftop panels standing on a flat roof."""
    return "".join(f'<path d="M{x+i*24} {y} l7 -15 h19 l-7 15z" fill="#2f6ea3" stroke="#9cc6e6" stroke-width="1"/><path d="M{x+i*24+10} {y} l7 -15 M{x+i*24+4} {y-7.5} h19" stroke="#9cc6e6" stroke-width=".8"/>' for i in range(n))


def house(x, w, h, lane, wall, solar=0, floors=1):
    y, o = G - h, []
    o.append(rect(x, y, w, h, wall) + rect(x - 4, y - 6, w + 8, 7, "#0d2438"))
    if solar:
        o.append(pv(x + 6, y - 6, solar))
    for f in range(floors):
        for i in range(int((w - 14) // 26)):
            if f == 0 and i == 1:
                continue
            o.append(win(x + 12 + i * 26, G - 40 - f * 38, lane))
    o.append(rect(x + 36, G - 34, 17, 34, "#0d2438"))
    return "".join(o)


def lamp(x):
    return (f'<path d="M{x} {G} V{G-92} q0 -12 12 -12 h12" fill="none" stroke="#6f8798" stroke-width="4"/>'
            f'<path d="M{x+14} {G-100} h20 l22 100 h-64z" fill="#ffd27a" opacity=".13"/><rect x="{x+14}" y="{G-106}" width="20" height="6" rx="2" fill="#ffe2a6"/>')


def body():
    o = [f'<path d="M0 330 C180 290 330 318 520 300 S900 250 1090 290 1400 270 1600 296 V{H} H0z" fill="#17405a"/>',
         f'<path d="M0 372 C240 340 420 372 660 350 S1100 330 1290 356 1500 340 1600 352 V{H} H0z" fill="#12344c"/>',
         rect(0, G, W, H - G, "#0a1e30")]
    # transmission tower, line, transformer
    o.append('<g stroke="#8fa9b9" stroke-width="3" fill="none"><path d="M88 420 L120 190 L152 420 M94 376 h52 M101 326 h38 M108 276 h24 M94 376 L139 326 M146 376 L101 326 M101 326 L132 276 M139 326 L108 276 M120 190 v-22"/>'
             '<path d="M70 226 h100 M78 262 h84"/></g>')
    o.append('<g class="sc-grid"><path d="M0 214 Q40 232 70 228 M170 228 Q260 300 352 306 M0 252 Q40 268 78 264 M162 264 Q260 330 352 320"/></g>')
    o.append('<g stroke="#8fa9b9" stroke-width="5"><path d="M352 420 V296 M408 420 V296 M338 306 h84"/></g>' + rect(362, 330, 36, 44, "#5f7a8c", 'rx="3"') + '<path d="M368 330 v-12 M380 330 v-12 M392 330 v-12" stroke="#b9cbd6" stroke-width="4"/>')
    # cables below ground
    o.append('<path class="sc-ord" d="M380 374 V452 H506"/><path class="sc-flow sc-from-grid" d="M380 374 V452 H506"/>')
    o.append('<circle cx="506" cy="452" r="5" fill="#cfe3ec"/><circle cx="552" cy="452" r="5" fill="#cfe3ec"/><path class="sc-blade" d="M506 452 H552"/>')
    drops = [820, 985, 1116]
    o.append('<path class="sc-pri" d="M552 452 H1132"/>' + "".join(f'<path class="sc-pri" d="M{x} 452 V420"/>' for x in drops) + '<path class="sc-pri" d="M648 452 V420"/>')
    o.append('<path class="sc-ord" d="M600 452 V484 H1530"/>' + "".join(f'<path class="sc-ord" d="M{x} 484 V420"/>' for x in (1212, 1318, 1426, 1530)))
    o.append('<path class="sc-flow sc-from-grid" d="M552 452 H1132"/><path class="sc-flow sc-from-grid" d="M600 484 H1530"/><path class="sc-flow sc-from-batt" d="M648 420 V452 H1132"/>')
    # battery
    o.append(rect(594, 352, 108, 68, "#dfe9ee", 'rx="3"') + rect(602, 361, 60, 50, "#c3d3dc") + "".join(rect(607 + i * 13, 367, 9, 38, "#0b7c77") for i in range(4)) + '<path d="M684 366 l-10 20 h9 l-4 17 13 -22 h-9z" fill="#0b7c77"/>')
    # clinic
    o.append(rect(748, 326, 144, 94, "#e8eff2") + rect(742, 318, 156, 9, "#0d2438") + pv(754, 318, 5) + rect(800, 338, 40, 34, "#fff") + rect(816, 342, 8, 26, "#c23b32") + rect(807, 351, 26, 8, "#c23b32")
             + win(762, 346, "", 24, 20) + win(854, 346, "", 24, 20) + win(762, 382, "", 24, 20) + rect(806, 384, 28, 36, "#0d2438") + win(809, 387, "", 22, 33) + win(854, 382, "", 24, 20))
    # water tower and pump house
    o.append('<path d="M956 420 L964 300 M1014 420 L1006 300 M960 366 h50 M960 366 L1008 330 M1010 366 L962 330" stroke="#a9bcc8" stroke-width="5" fill="none"/><path d="M946 246 h78 v46 q-39 18 -78 0z" fill="#cfdde4"/><path d="M942 246 q43 -26 86 0z" fill="#8ba3b2"/><path d="M985 258 q14 18 0 27 q-14 -9 0 -27z" fill="#2f86b5"/>'
             + rect(1022, 386, 34, 34, "#b9c9d3") + win(1031, 394, "", 16, 13))
    # anganwadi
    o.append(rect(1080, 356, 84, 64, "#d9b56a") + '<path d="M1072 358 L1122 322 L1172 358z" fill="#7d4a33"/>' + win(1090, 372, "", 18, 18) + rect(1114, 384, 20, 36, "#5b3626") + win(1140, 372, "", 18, 18) + '<circle cx="1122" cy="345" r="6" fill="#f3e4bf"/>')
    # ordinary lanes
    o += [house(1186, 78, 74, "sc-l1", "#8fb0bf", 2), house(1276, 94, 112, "sc-l2", "#a9c0ca", 3, 2), house(1384, 78, 70, "sc-l3", "#93a7c0", 2), house(1476, 108, 108, "sc-l4", "#b8c8cf", 3, 2)]
    o += [lamp(722), lamp(912), lamp(1060)]
    return "".join(o)


def svg(cls="", attrs=""):
    return f'<svg class="scene {cls}" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" {attrs}><style>{CSS}</style>{body()}</svg>'


def still():
    """Stand-alone picture with its own sky, during a cut."""
    sky = '<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0c2a42"/><stop offset=".62" stop-color="#2b647c"/><stop offset=".8" stop-color="#d9a45c"/></linearGradient></defs>' + rect(0, 0, W, H, "url(#sky)")
    return f'<svg class="sc-cut" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg"><style>{CSS}</style>{sky}{body()}</svg>\n'
