"""Website inspector (FR-WI-1..3): lists the fonts a page uses, with weights, sizes and elements.

With Playwright and a Chromium-based browser available, the page is loaded headless and the
computed styles of its elements are read (what the browser actually renders). Otherwise the
page's HTML and stylesheets are fetched and parsed. Both modes respect robots.txt, rate-limit
requests per domain and refuse private network addresses.
"""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from .config import settings
from .engine.catalogue import catalogue
from .limits import hit
from .netfetch import UA, FetchError, check_url, fetch

log = logging.getLogger("fontlens.inspector")
GENERICS = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "ui-sans-serif", "ui-serif",
            "ui-monospace", "ui-rounded", "math", "emoji", "fangsong", "inherit", "initial", "unset", "revert",
            "-apple-system", "blinkmacsystemfont", "revert-layer"}
SYSTEM_STACK = {"-apple-system", "blinkmacsystemfont", "segoe ui", "roboto", "helvetica neue", "arial", "helvetica",
                "apple color emoji", "segoe ui emoji", "segoe ui symbol", "noto color emoji"}
ELEMENTS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "a", "button", "li", "nav", "header", "footer", "label", "input",
            "textarea", "select", "blockquote", "code", "pre", "strong", "em", "small", "td", "th", "figcaption", "span", "body"]
TIME_BUDGET = 10.0


class InspectError(ValueError):
    pass


# ---------- robots.txt and politeness ----------

_robots: dict[str, tuple[float, RobotFileParser | None]] = {}


def allowed_by_robots(url: str) -> bool:
    p = urlsplit(url)
    origin = f"{p.scheme}://{p.netloc}"
    cached = _robots.get(origin)
    if not cached or cached[0] < time.time() - 3600:
        rp: RobotFileParser | None = RobotFileParser()
        try:
            r = fetch(origin + "/robots.txt", max_bytes=500_000, timeout=5)
            if r.status_code in (401, 403):
                rp.disallow_all = True
            elif r.status_code == 200:
                rp.parse(r.text.splitlines())
            else:
                rp = None
        except Exception:  # noqa: BLE001 - unreachable robots.txt: allowed
            rp = None
        _robots[origin] = cached = (time.time(), rp)
    rp = cached[1]
    return rp is None or rp.can_fetch(UA.split("/")[0], url)


def polite(url: str) -> None:
    host = urlsplit(url).hostname or ""
    hit(f"domain:{host}", 6, 60)  # at most 6 inspections a minute per site


# ---------- CSS parsing ----------

def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def split_top(s: str, sep: str) -> list[str]:
    out, depth, quote, cur = [], 0, "", []
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            out.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    out.append("".join(cur))
    return out


def rules(css: str) -> list[tuple[str, str]]:
    """Flattens a stylesheet into (prelude, body) pairs, descending into @media/@supports/@layer."""
    css = _strip_comments(css)
    out, i, n = [], 0, len(css)
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        prelude = css[i:j].strip()
        semi = prelude.rfind(";")  # statements like @import ...; @charset ...; before the block
        if semi >= 0:
            prelude = prelude[semi + 1:].strip()
        depth, k = 1, j + 1
        while k < n and depth:
            if css[k] == "{":
                depth += 1
            elif css[k] == "}":
                depth -= 1
            k += 1
        body = css[j + 1:k - 1]
        if prelude.startswith(("@media", "@supports", "@layer", "@container", "@document")):
            out.extend(rules(body))
        elif not prelude.startswith("@") or prelude.startswith("@font-face"):
            out.append((prelude, body))
        i = k
    return out


def declarations(body: str) -> dict[str, str]:
    d = {}
    for part in split_top(body, ";"):
        if ":" in part:
            k, v = part.split(":", 1)
            d[k.strip().lower()] = re.sub(r"\s*!important\s*$", "", v.strip())
    return d


def families(value: str) -> list[str]:
    return [f.strip().strip("\"'").strip() for f in split_top(value, ",") if f.strip()]


def parse_font_shorthand(v: str) -> tuple[str | None, str | None, str | None]:
    """Returns (family list, weight, size) from a `font:` shorthand."""
    m = re.search(r"(\d*\.?\d+(?:px|pt|em|rem|%|vw|vh|ch)|xx-small|x-small|small|medium|large|x-large|xx-large|smaller|larger)"
                  r"(?:\s*/\s*\S+)?\s+(.+)$", v)
    if not m:
        return None, None, None
    before = v[:m.start()]
    w = re.search(r"\b(bold|bolder|lighter|normal|[1-9]00)\b", before)
    return m.group(2), w.group(1) if w else None, m.group(1)


def resolve_vars(v: str, props: dict[str, str], depth: int = 0) -> str:
    """Replaces var(--name, fallback) with the custom property's value (declared anywhere)."""
    if depth > 5 or "var(" not in v:
        return v
    out = re.sub(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)",
                 lambda m: props.get(m.group(1), (m.group(2) or "").strip()), v)
    return resolve_vars(out, props, depth + 1)


WEIGHT_WORDS = {"normal": 400, "bold": 700, "bolder": 700, "lighter": 300}


def norm_weight(w: str | None) -> int | None:
    if not w:
        return None
    w = w.strip().lower()
    if w in WEIGHT_WORDS:
        return WEIGHT_WORDS[w]
    return int(w) if re.fullmatch(r"[1-9]00", w) else None


def element_of(selector: str) -> str:
    last = re.split(r"[\s>+~]+", selector.strip())[-1] if selector.strip() else ""
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9]*)", last)
    tag = m.group(1).lower() if m else ""
    if selector.strip() in (":root", "html", "*") or tag in ("html", "body"):
        return "body"
    return tag if tag in ELEMENTS else ""


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.styles: list[str] = []
        self.inline: list[tuple[str, str]] = []
        self.tags: set[str] = set()
        self.title = ""
        self._in_style = self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.add(tag)
        if tag == "link" and "stylesheet" in (a.get("rel") or "").lower() and a.get("href"):
            self.links.append(a["href"])
        if tag == "style":
            self._in_style = True
            self.styles.append("")
        if tag == "title":
            self._in_title = True
        if a.get("style"):
            self.inline.append((tag, a["style"]))

    def handle_endtag(self, tag):
        if tag == "style":
            self._in_style = False
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_style:
            self.styles[-1] += data
        elif self._in_title:
            self.title += data


def _static(url: str, deadline: float) -> dict:
    r = fetch(url, max_bytes=3_000_000, timeout=8, accept="text/html,application/xhtml+xml")
    if r.status_code >= 400:
        raise InspectError(f"The page returned HTTP {r.status_code}.")
    if "html" not in r.headers.get("content-type", "text/html"):
        raise InspectError("That address isn't a web page.")
    base = r.final_url
    h = _Html()
    h.feed(r.text)
    sheets: list[tuple[str, str]] = [("inline <style>", s) for s in h.styles]
    queue = [urljoin(base, href) for href in h.links][:15]
    seen: set[str] = set()
    google_families: list[str] = []
    def get_css(href: str) -> tuple[str, str] | None:
        try:
            cr = fetch(href, max_bytes=1_500_000, timeout=5, accept="text/css")
            return (href, cr.text) if cr.status_code == 200 else None
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(6) as pool:
        for _round in range(2):  # stylesheets, then the @imports they pull in
            batch = [h for h in dict.fromkeys(queue) if h not in seen][:20]
            queue = []
            if not batch or time.monotonic() > deadline:
                break
            seen.update(batch)
            for href in batch:
                if "fonts.googleapis.com" in href:
                    google_families += [re.split(r"[:&]", f)[0].replace("+", " ") for f in re.findall(r"family=([^&]+)", href)]
            for got in pool.map(get_css, batch, timeout=max(1, deadline - time.monotonic())):
                if got:
                    sheets.append(got)
                    queue += [urljoin(got[0], imp) for imp in re.findall(r"@import\s+(?:url\()?['\"]?([^'\")\s;]+)", got[1])[:5]]
    props: dict[str, str] = {}
    parsed = []
    for src, css in sheets:
        for prelude, body in rules(css):
            d = declarations(body)
            parsed.append((src, prelude, d))
            for k, v in d.items():
                if k.startswith("--"):
                    props[k] = v
    usage: dict[str, dict] = defaultdict(lambda: {"weights": set(), "sizes": set(), "elements": set(), "selectors": [], "rules": 0})
    faces: dict[str, set] = defaultdict(set)
    for _src, prelude, d in parsed:
        if prelude.startswith("@font-face"):
            fam = families(d.get("font-family", ""))
            if fam:
                faces[fam[0]].add(norm_weight(d.get("font-weight", "400").split()[0]) or 400)
            continue
        fam_v, w, size = d.get("font-family"), d.get("font-weight"), d.get("font-size")
        if "font" in d:
            f2, w2, s2 = parse_font_shorthand(resolve_vars(d["font"], props))
            fam_v, w, size = fam_v or f2, w or w2, size or s2
        if not fam_v:
            continue
        stack = families(resolve_vars(fam_v, props))
        primary = next((f for f in stack if f.lower() not in GENERICS), None)
        if not primary:
            continue
        u = usage[primary]
        u["rules"] += 1
        u["stack"] = stack
        if (nw := norm_weight(resolve_vars(w, props) if w else None)):
            u["weights"].add(nw)
        if size:
            u["sizes"].add(resolve_vars(size, props))
        for sel in split_top(prelude, ","):
            sel = sel.strip()
            el = element_of(sel)
            if el:
                u["elements"].add(el)
            if len(u["selectors"]) < 8 and sel:
                u["selectors"].append(sel[:80])
    for tag, style in h.inline:
        d = declarations(style)
        if "font-family" in d:
            stack = families(resolve_vars(d["font-family"], props))
            primary = next((f for f in stack if f.lower() not in GENERICS), None)
            if primary:
                usage[primary]["rules"] += 1
                usage[primary]["elements"].add(tag if tag in ELEMENTS else "")
    for g in google_families:
        usage[g]["rules"] += 0
        usage[g]["google"] = True
    fonts = []
    for fam, u in usage.items():
        fonts.append({"family": fam, "weights": sorted(u["weights"] | faces.get(fam, set())) or [400],
                      "sizes": sorted(u["sizes"])[:12], "elements": sorted(e for e in u["elements"] if e),
                      "selectors": u["selectors"], "uses": u["rules"], "stack": u.get("stack", [fam]),
                      "loaded_as": "Google Fonts" if u.get("google") else "@font-face" if fam in faces else
                      ("system font" if fam.lower() in SYSTEM_STACK else "local or unknown")})
    return {"title": h.title.strip()[:200], "final_url": base, "fonts": fonts, "mode": "static",
            "stylesheets": len(sheets), "font_faces": sorted(faces)}


# ---------- headless browser mode ----------

_COLLECT_JS = """
(tags) => {
  const out = {};
  const loaded = new Set([...document.fonts].filter(f => f.status === 'loaded').map(f => f.family.replace(/^["']|["']$/g, '').toLowerCase()));
  const generic = new Set(['serif','sans-serif','monospace','cursive','fantasy','system-ui','ui-sans-serif','ui-serif','ui-monospace','-apple-system','blinkmacsystemfont']);
  const els = document.querySelectorAll(tags.join(','));
  let n = 0;
  for (const el of els) {
    if (++n > 4000) break;
    if (!el.offsetParent && el.tagName !== 'BODY') continue;
    const txt = [...el.childNodes].some(c => c.nodeType === 3 && c.textContent.trim());
    if (!txt && el.tagName !== 'BODY') continue;
    const cs = getComputedStyle(el);
    const stack = cs.fontFamily.split(',').map(s => s.trim().replace(/^["']|["']$/g, ''));
    let used = stack.find(f => loaded.has(f.toLowerCase())) || stack.find(f => !generic.has(f.toLowerCase()) && document.fonts.check(`16px "${f}"`)) || stack[0];
    const k = used;
    const o = out[k] || (out[k] = {weights: {}, sizes: {}, elements: {}, stack, webfont: loaded.has(used.toLowerCase()), uses: 0});
    o.uses++; o.weights[cs.fontWeight] = 1; o.sizes[cs.fontSize] = 1; o.elements[el.tagName.toLowerCase()] = 1;
  }
  return {title: document.title, fonts: out};
}
"""


def _browser_available() -> str | None:
    mode = settings().inspector_browser
    if mode == "off":
        return None
    try:
        import playwright  # noqa: F401
    except ImportError:
        return None
    return mode


def _headless(url: str, channel: str) -> dict:
    from playwright.sync_api import sync_playwright
    allowed_hosts: dict[str, bool] = {}

    def guard(route):
        host = urlsplit(route.request.url).hostname or ""
        if route.request.url.startswith(("data:", "blob:")):
            return route.continue_()
        if host not in allowed_hosts:
            try:
                check_url(route.request.url)
                allowed_hosts[host] = True
            except FetchError:
                allowed_hosts[host] = False
        if not allowed_hosts[host] or route.request.resource_type in ("media", "websocket"):
            return route.abort()
        return route.continue_()

    with sync_playwright() as p:
        kw = {"channel": channel} if channel in ("msedge", "chrome") else {}
        browser = p.chromium.launch(headless=True, **kw)
        try:
            page = browser.new_page(user_agent=UA, viewport={"width": 1280, "height": 900}, java_script_enabled=True)
            page.route("**/*", guard)
            page.goto(url, wait_until="domcontentloaded", timeout=8000)
            try:
                page.wait_for_load_state("networkidle", timeout=1500)
            except Exception:  # noqa: BLE001 - busy pages never go idle; use what loaded
                pass
            page.evaluate("document.fonts.ready")
            data = page.evaluate(_COLLECT_JS, ELEMENTS)
            final = page.url
        finally:
            browser.close()
    fonts = []
    for fam, o in data["fonts"].items():
        fonts.append({"family": fam, "weights": sorted({int(w) for w in o["weights"] if w.isdigit()}),
                      "sizes": sorted(o["sizes"], key=lambda s: float(re.sub(r"[^\d.]", "", s) or 0)),
                      "elements": sorted(o["elements"]), "selectors": [], "uses": o["uses"], "stack": o["stack"],
                      "loaded_as": "web font" if o["webfont"] else
                      ("generic fallback" if fam.lower() in GENERICS else "system or local font")})
    return {"title": data["title"][:200], "final_url": final, "fonts": fonts, "mode": "rendered"}


def inspect(url: str) -> dict:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        check_url(url)
    except FetchError as e:
        raise InspectError(str(e)) from e
    polite(url)
    if not allowed_by_robots(url):
        raise InspectError("This site's robots.txt asks automated tools not to load this page, so FontLens won't inspect it.")
    t0 = time.monotonic()
    result = None
    channel = _browser_available()
    if channel:
        for ch in ([channel] if channel not in ("auto",) else ["msedge", "chrome", "chromium"]):
            try:
                result = _headless(url, ch)
                break
            except Exception as e:  # noqa: BLE001 - browser missing or page failed: try the next, then static
                log.info("headless %s failed: %s", ch, str(e)[:200])
    if result is None:
        try:
            result = _static(url, t0 + TIME_BUDGET)
        except FetchError as e:
            raise InspectError("That page is larger than 3 MB." if str(e) == "too_large" else str(e)) from e
        except InspectError:
            raise
        except Exception as e:  # noqa: BLE001
            raise InspectError("Couldn't load that page. Check the address and try again.") from e
    cat = catalogue()
    for f in result["fonts"]:
        fam = cat.get(f["family"])
        f["catalogue"] = fam.info() if fam else None
    result["fonts"].sort(key=lambda f: (f["family"].lower() in GENERICS, -f["uses"]))
    result["url"] = url
    result["processing_ms"] = round((time.monotonic() - t0) * 1000)
    return result
