#!/usr/bin/env python3
"""Agrégateur d'actualités aéronautiques, 100 % statique.

1. Lit sources.json et categories.json.
2. Télécharge chaque flux RSS / Atom (bibliothèque standard Python uniquement).
3. Fusionne avec l'archive data/articles.json (aucune base de données).
4. Classe chaque article (catégorie de la source + mots-clés).
5. Génère le site statique dans public/ : une page HTML par catégorie,
   un flux RSS par catégorie, le JSON et une page « Sources » avec l'état des flux.

Usage :
    python3 scripts/build.py                 # récupère les flux et génère le site
    python3 scripts/build.py --offline DIR   # utilise des fichiers XML locaux (tests)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import email.utils
import hashlib
import html
import json
import re
import shutil
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "articles.json"
STATUS = ROOT / "data" / "status.json"
OUT = ROOT / "public"
TEMPLATES = ROOT / "templates"

KEEP_DAYS = 45          # durée de conservation des articles dans l'archive
MAX_PER_SOURCE = 40     # articles retenus par flux et par passage
PAGE_SIZE = 300         # articles max affichés par page
USER_AGENT = "Mozilla/5.0 (compatible; WingtipsHub/1.0; static news aggregator)"

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "media": "http://search.yahoo.com/mrss/",
}

TZ_PARIS = dt.timezone(dt.timedelta(hours=1))  # affichage ; heure d'hiver de Bruxelles/Paris


# ---------------------------------------------------------------- utilitaires
def norm(text: str) -> str:
    """Minuscules sans accents, pour la recherche de mots-clés."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def strip_html(text: str, limit: int = 280) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    # Supprime les mentions WordPress du type « L’article X est apparu en premier sur Y. »
    text = re.sub(r"(The post|L[’']article) .{0,200}? (appeared first on|est apparu en premier sur) .*$", "", text)
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def parse_date(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        d = None
    if d is None:
        try:
            d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def text_of(el, path: str) -> str:
    found = el.find(path, NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def find_image(item) -> str:
    for path in ("media:content", "media:thumbnail"):
        m = item.find(path, NS)
        if m is not None and m.get("url"):
            return m.get("url")
    enc = item.find("enclosure")
    if enc is not None and (enc.get("type") or "").startswith("image") and enc.get("url"):
        return enc.get("url")
    raw = text_of(item, "content:encoded") or text_of(item, "description")
    m = re.search(r'<img[^>]+src="([^"]+)"', raw)
    return m.group(1) if m else ""


# ---------------------------------------------------------------- parsing
def parse_feed(xml_bytes: bytes) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    items = []
    tag = root.tag.lower()
    if tag.endswith("rss") or tag.endswith("rdf"):
        nodes = root.findall("./channel/item") or root.findall(".//{*}item")
        for it in nodes:
            title = text_of(it, "title") or text_of(it, "{*}title")
            link = text_of(it, "link") or text_of(it, "{*}link") or text_of(it, "guid")
            date = text_of(it, "pubDate") or text_of(it, "dc:date")
            summary = text_of(it, "description") or text_of(it, "content:encoded")
            items.append({"title": title, "link": link, "date": date,
                          "summary": summary, "image": find_image(it)})
    elif tag.endswith("feed"):
        for en in root.findall("atom:entry", NS):
            link = ""
            for l in en.findall("atom:link", NS):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href", "")
                    break
            date = text_of(en, "atom:published") or text_of(en, "atom:updated")
            summary = text_of(en, "atom:summary") or text_of(en, "atom:content")
            items.append({"title": text_of(en, "atom:title"), "link": link, "date": date,
                          "summary": summary, "image": find_image(en)})
    else:
        raise ValueError(f"format inconnu ({root.tag})")
    return items


def fetch(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- classement
def compile_rules(categories):
    rules = {}
    for c in categories:
        words = [re.escape(norm(k)) for k in c.get("keywords", []) if k.strip()]
        if words:
            rules[c["id"]] = re.compile(r"(?<![\w-])(" + "|".join(words) + r")(?![\w])")
    return rules


def classify(article, source, rules) -> list[str]:
    cats = [source["category"]]
    hay = norm(article["title"] + " " + article["summary"])
    for cid, rx in rules.items():
        if cid not in cats and rx.search(hay):
            cats.append(cid)
    return cats


# ---------------------------------------------------------------- collecte
def collect(sources, offline_dir: Path | None):
    def one(src):
        try:
            if offline_dir:
                f = offline_dir / f"{src['id']}.xml"
                if not f.exists():
                    return src, [], "hors ligne : pas de fichier d'exemple pour ce flux"
                raw = f.read_bytes()
            else:
                raw = fetch(src["url"])
            entries = parse_feed(raw)
            return src, entries, None
        except Exception as e:  # un flux en panne ne bloque jamais le site
            return src, [], f"{type(e).__name__}: {e}"[:200]

    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, sources))


def build_articles(results, rules, archive, now):
    by_id = {a["id"]: a for a in archive}
    status = []
    for src, entries, error in results:
        added = 0
        for e in entries[:MAX_PER_SOURCE]:
            if not e["title"] or not e["link"]:
                continue
            aid = hashlib.sha1(e["link"].encode()).hexdigest()[:16]
            d = parse_date(e["date"]) or now
            if d > now + dt.timedelta(hours=2):
                d = now
            art = {
                "id": aid,
                "title": html.unescape(strip_html(e["title"], 300)),
                "link": e["link"],
                "summary": strip_html(e["summary"]),
                "image": e["image"] if e["image"].startswith("https://") else "",
                "date": d.isoformat(),
                "source": src["id"],
                "source_name": src["name"],
                "lang": src.get("lang", ""),
            }
            art["categories"] = classify(art, src, rules)
            if aid not in by_id:
                added += 1
            by_id[aid] = {**by_id.get(aid, {}), **art}
        status.append({"id": src["id"], "name": src["name"], "url": src["url"],
                       "site": src.get("site", ""), "category": src["category"],
                       "ok": error is None, "error": error, "items": len(entries),
                       "new": added, "checked": now.isoformat()})
    cutoff = now - dt.timedelta(days=KEEP_DAYS)
    articles = [a for a in by_id.values() if parse_date(a["date"]) >= cutoff]
    # Dédoublonne les mêmes titres repris par plusieurs agrégateurs (Google Actualités…)
    seen, unique = set(), []
    for a in sorted(articles, key=lambda a: a["date"], reverse=True):
        key = norm(a["title"])[:90]
        if key in seen:
            continue
        seen.add(key)
        unique.append(a)
    return unique, status


# ---------------------------------------------------------------- rendu
def tr(value, lang: str, default_lang: str) -> str:
    """Un texte simple, ou un dictionnaire {langue: texte}."""
    if isinstance(value, dict):
        return value.get(lang) or value.get(default_lang) or next(iter(value.values()))
    return value


def fmt_date(iso: str, months: list[str]) -> str:
    d = parse_date(iso).astimezone(TZ_PARIS)
    return f"{d.day} {months[d.month - 1]} {d:%H:%M}"


def render_card(a, labels, months) -> str:
    e = html.escape
    tags = "".join(
        f'<a class="tag tag-{c}" href="{c}.html">{e(labels[c])}</a>'
        for c in a["categories"] if c in labels)
    img = (f'<img loading="lazy" src="{e(a["image"])}" alt="" referrerpolicy="no-referrer">'
           if a.get("image") else "")
    return (
        f'<article class="card" data-lang="{e(a["lang"])}" data-cats="{" ".join(a["categories"])}">'
        f'{img}<div class="body">'
        f'<div class="meta"><span class="src">{e(a["source_name"])}</span>'
        f'<time datetime="{e(a["date"])}">{fmt_date(a["date"], months)}</time>'
        f'<span class="lang">{e(a["lang"].upper())}</span></div>'
        f'<h2><a href="{e(a["link"])}" target="_blank" rel="noopener">{e(a["title"])}</a></h2>'
        f'<p>{e(a["summary"])}</p><div class="tags">{tags}</div></div></article>')


def render_sidebar(sections, lang, default_lang, title) -> str:
    """Colonne de liens : une rubrique repliable par [[section]] de links.toml."""
    e = html.escape
    parts = []
    for sec in sections:
        items = []
        for l in sec.get("link", []):
            note = f' <small>{e(tr(l["note"], lang, default_lang))}</small>' if l.get("note") else ""
            items.append(f'<li><a href="{e(l["url"])}" target="_blank" rel="noopener">'
                         f'{e(tr(l["label"], lang, default_lang))}</a>{note}</li>')
        opened = " open" if sec.get("open") else ""
        parts.append(f'<details class="sec"{opened}><summary>{e(tr(sec["title"], lang, default_lang))}</summary>'
                     f'<ul>{"".join(items)}</ul></details>')
    return (f'<aside class="side" aria-label="{e(title)}"><h2 class="side-title">{e(title)}</h2>'
            + "".join(parts) + "</aside>")


def rss(title, link_base, articles, cat_id, lang):
    e = html.escape
    items = []
    for a in articles[:100]:
        pub = email.utils.format_datetime(parse_date(a["date"]))
        items.append(
            f"<item><title>{e(a['title'])}</title><link>{e(a['link'])}</link>"
            f"<guid isPermaLink=\"false\">{a['id']}</guid><pubDate>{pub}</pubDate>"
            f"<source url=\"{e(link_base)}\">{e(a['source_name'])}</source>"
            f"<description>{e(a['summary'])}</description></item>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
            f"<title>{e(title)}</title><link>{e(link_base)}{lang}/{cat_id}.html</link>"
            f"<description>{e(title)}</description><language>{lang}</language>"
            + "".join(items) + "</channel></rss>\n")


def render_donation(cfg, T, where) -> str:
    """Bloc « Soutenir » discret : en bas de la colonne (where='side') ou dans le pied de page."""
    d = cfg.get("donation", {})
    if not d.get("enabled") or not d.get("url"):
        return ""
    e = html.escape
    url = e(d["url"])
    if where == "footer":
        return f' · <a class="donate-link" href="{url}" target="_blank" rel="noopener">♥ {e(T["donate_button"])}</a>'
    qr = (f'<div class="qr" data-qr="{url}" role="img" aria-label="{e(T["donate_qr"])}"></div>'
          f'<small>{e(T["donate_qr"])}</small>') if d.get("qr") else ""
    return (f'<section class="donate"><h3>♥ {e(T["donate_title"])}</h3><p>{e(T["donate_text"])}</p>'
            f'<a class="donate-btn" href="{url}" target="_blank" rel="noopener">{e(T["donate_button"])}</a>{qr}</section>')


def render_lang(lang, i18n, articles, status, categories, links, now, site_url, tpl, cfg=None):
    """Génère toutes les pages d'une langue dans public/<lang>/."""
    e = html.escape
    langs = i18n["languages"]
    default = langs[0]
    T = i18n[lang]
    out = OUT / lang
    out.mkdir(parents=True, exist_ok=True)
    labels = {c["id"]: tr(c["label"], lang, default) for c in categories}
    updated = now.astimezone(TZ_PARIS).strftime("%d/%m/%Y %H:%M")
    cfg = cfg or {}
    sidebar = render_sidebar(links.get("section", []), lang, default, T["shortcuts"])
    sidebar = sidebar.replace("</aside>", render_donation(cfg, T, "side") + "</aside>")
    qr_script = ('<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js" defer></script>'
                 if cfg.get("donation", {}).get("enabled") and cfg.get("donation", {}).get("qr") else "")

    def page(name, title, active, content, extra_head=""):
        nav = [f'<a href="index.html"{" class=active" if active == "index" else ""}>{e(T["all"])}</a>']
        for c in categories:
            cls = " class=active" if active == c["id"] else ""
            nav.append(f'<a href="{c["id"]}.html"{cls}>{c["icon"]} {e(labels[c["id"]])}</a>')
        nav.append(f'<a href="sources.html"{" class=active" if active == "sources" else ""}>{e(T["sources"])}</a>')
        switch = "".join(
            f'<a href="../{l}/{name}" hreflang="{l}" lang="{l}" title="{e(i18n[l]["name"])}"'
            f'{" class=active aria-current=true" if l == lang else ""} data-ui-lang="{l}">{l.upper()}</a>'
            for l in langs)
        alt = "".join(f'<link rel="alternate" hreflang="{l}" href="../{l}/{name}">' for l in langs)
        html_out = (tpl.replace("{{lang}}", lang)
                    .replace("{{title}}", e(title))
                    .replace("{{nav}}", "\n".join(nav))
                    .replace("{{langswitch}}", switch)
                    .replace("{{sidebar}}", sidebar)
                    .replace("{{content}}", content)
                    .replace("{{footer}}", e(T["footer"].format(date=updated)) + render_donation(cfg, T, "footer"))
                    .replace("{{new}}", e(T["new"]))
                    .replace("{{extra_head}}", alt + extra_head + qr_script))
        (out / name).write_text(html_out, encoding="utf-8")

    article_langs = sorted({a["lang"] for a in articles if a["lang"]})
    opts = "".join(f'<option value="{l}">{l.upper()}</option>' for l in article_langs)
    toolbar = (f'<div class="toolbar"><input id="q" type="search" placeholder="{e(T["filter"])}" aria-label="{e(T["filter"])}">'
               f'<select id="alang" aria-label="{e(T["article_lang"])}" title="{e(T["article_lang"])}">'
               f'<option value="">{e(T["any_lang"])}</option>{opts}</select></div>')

    def listing(arts, cat_id, title):
        cards = "\n".join(render_card(a, labels, T["months"]) for a in arts[:PAGE_SIZE])
        if not cards:
            cards = f'<p class="empty">{e(T["empty"])}</p>'
        feed = f'<a class="rsslink" href="feed-{cat_id}.xml">{e(T["rss"])}</a>'
        head = f'<link rel="alternate" type="application/rss+xml" title="{e(title)}" href="feed-{cat_id}.xml">'
        content = f'<header class="pagehead"><h1>{e(title)}</h1>{feed}</header>{toolbar}<div id="list">{cards}</div>'
        page(f"{cat_id}.html", title, cat_id, content, head)
        (out / f"feed-{cat_id}.xml").write_text(
            rss(f"Wingtips Hub – {title}", site_url, arts, cat_id, lang), encoding="utf-8")

    listing(articles, "index", T["all_title"])
    for c in categories:
        listing([a for a in articles if c["id"] in a["categories"]], c["id"], labels[c["id"]])

    rows = []
    for s in sorted(status, key=lambda s: (s["ok"], s["name"])):
        state = "✅" if s["ok"] else "❌"
        err = f'<br><small>{e(s["error"])}</small>' if s["error"] else ""
        rows.append(
            f'<tr><td>{state}</td><td><a href="{e(s["site"] or s["url"])}" target="_blank" rel="noopener">{e(s["name"])}</a>{err}</td>'
            f'<td>{e(labels.get(s["category"], s["category"]))}</td>'
            f'<td>{s["items"]}</td><td><a href="{e(s["url"])}">{e(T["feed"])}</a></td></tr>')
    ok = sum(s["ok"] for s in status)
    content = (f'<header class="pagehead"><h1>{e(T["sources"])}</h1></header>'
               f'<p>{e(T["sources_intro"].format(ok=ok, n=len(status)))}</p>'
               f'<div class="scroll"><table class="sources"><thead><tr><th></th><th>{e(T["col_source"])}</th>'
               f'<th>{e(T["col_category"])}</th><th>{e(T["col_items"])}</th><th></th></tr></thead>'
               f'<tbody>{"".join(rows)}</tbody></table></div>')
    page("sources.html", T["sources"], "sources", content)


def render_site(articles, status, categories, now, site_url):
    import tomllib
    i18n = tomllib.loads((ROOT / "i18n.toml").read_text(encoding="utf-8"))
    links_file = ROOT / "links.toml"
    links = tomllib.loads(links_file.read_text(encoding="utf-8")) if links_file.exists() else {}
    cfg_file = ROOT / "config.toml"
    cfg = tomllib.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    tpl = (TEMPLATES / "page.html").read_text(encoding="utf-8")
    shutil.copy(TEMPLATES / "style.css", OUT / "style.css")
    shutil.copy(TEMPLATES / "app.js", OUT / "app.js")
    for lang in i18n["languages"]:
        render_lang(lang, i18n, articles, status, categories, links, now, site_url, tpl, cfg)
    # Page d'accueil racine : redirige vers la langue choisie ou celle du navigateur
    langs = i18n["languages"]
    choices = " · ".join(f'<a href="{l}/index.html">{html.escape(i18n[l]["name"])}</a>' for l in langs)
    (OUT / "index.html").write_text(
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Wingtips Hub</title>'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<script>(function(){{var L={json.dumps(langs)},s=null;try{{s=localStorage.getItem("wingtips-ui-lang")}}catch(e){{}}'
        'var n=(navigator.languages||[navigator.language||""]).map(function(x){return x.slice(0,2).toLowerCase()});'
        'var l=[s].concat(n).filter(function(x){return L.indexOf(x)>=0})[0]||L[0];location.replace(l+"/index.html")})();</script>'
        f'</head><body><p>Wingtips Hub : {choices}</p></body></html>', encoding="utf-8")
    (OUT / "articles.json").write_text(json.dumps(articles, ensure_ascii=False), encoding="utf-8")
    (OUT / ".nojekyll").write_text("")


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", type=Path, help="dossier de fichiers <id>.xml à utiliser au lieu d'Internet")
    ap.add_argument("--site-url", default="", help="URL publique du site (pour les flux RSS générés)")
    args = ap.parse_args(argv)

    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))["sources"]
    sources = [s for s in sources if s.get("enabled", True)]
    categories = json.loads((ROOT / "categories.json").read_text(encoding="utf-8"))["categories"]
    archive = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else []
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    results = collect(sources, args.offline)
    articles, status = build_articles(results, compile_rules(categories), archive, now)

    DATA.parent.mkdir(exist_ok=True)
    DATA.write_text(json.dumps(articles, ensure_ascii=False, indent=1), encoding="utf-8")
    STATUS.write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    render_site(articles, status, categories, now, args.site_url.rstrip("/") + "/")

    failed = [s for s in status if not s["ok"]]
    print(f"{len(articles)} articles, {len(status) - len(failed)}/{len(status)} flux OK")
    for s in failed:
        print(f"  ✗ {s['name']}: {s['error']}", file=sys.stderr)


if __name__ == "__main__":
    main()
