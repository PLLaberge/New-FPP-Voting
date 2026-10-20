"""Refresh the static fallback lists on the website's Playlists page.

The page (laberge.christmas) draws its song lists in the browser from
/api/catalog; the lists written into the page itself only show if the Pi is
unreachable (CLAUDE.md section 15). They go stale as songs are added, so run
this to rewrite them from the live catalogue:

    python tools/refresh_playlist_fallback.py [--dry] [--page 703]

--dry builds the lists and prints a summary without touching WordPress.
Otherwise it logs in as a WordPress admin (the password is asked for with a
hidden prompt, or read from WPPW) and updates the page.

Needs `playwright` and its Chromium (`pip install playwright`, then
`python -m playwright install chromium`): the host's firewall refuses a plain
HTTP login to wp-login.php, so the login runs in a real browser. Only the two
<div data-fppvote-show> boxes and the "annotated (YEAR)" sentence are
rewritten; the rest of the page is left alone.
"""
import argparse
import getpass
import html
import json
import os
import re
import sys
import urllib.request

CATALOG_URL = "https://songvote.ca/api/catalog"
SITE = "https://laberge.christmas"
SHOWS = ("christmas", "nye")


def fetch_catalog(url=CATALOG_URL):
    # Cloudflare turns away Python's default user agent.
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def _line(song, year):
    text = song["title"] + (" - " + song["artist"] if song.get("artist") else "")
    if song.get("new"):
        text += f" ({year})"
    return html.escape(text, quote=False)


def render_section(section, year):
    """The same markup the page's script draws, so the fallback looks alike."""
    multi = len(section["groups"]) > 1
    out = []
    for g in section["groups"]:
        if multi or g["category"] != "Other":
            name = "More songs" if g["category"] == "Other" else g["category"]
            out.append(f"<p><strong>{html.escape(name, quote=False)}</strong></p>")
        items = "\n".join(f"<li>{_line(s, year)}</li>" for s in g["songs"])
        out.append(f"<ul>\n{items}\n</ul>")
    return "\n".join(out)


def rewrite_page(content, catalog):
    year = catalog["season_year"]
    sections = {s["show_id"]: s for s in catalog["sections"]}
    for show in SHOWS:
        if show not in sections:
            raise ValueError(f"catalogue has no {show!r} section")
        body = render_section(sections[show], year)
        content, n = re.subn(
            r'(<div data-fppvote-show="%s">).*?(</div>)' % show,
            lambda m: f"{m.group(1)}\n{body}\n{m.group(2)}",
            content, count=1, flags=re.S)
        if n != 1:
            raise ValueError(f"page has no data-fppvote-show={show!r} box")
    return re.sub(r"annotated \(\d{4}\)", f"annotated ({year})", content)


def _update_page(page_id, catalog):
    from playwright.sync_api import sync_playwright
    password = os.environ.get("WPPW") or getpass.getpass("WordPress admin password: ")
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        try:
            pg = browser.new_page()
            pg.goto(SITE + "/wp-login.php")
            pg.fill("#user_login", os.environ.get("WPUSER", "admin"))
            pg.fill("#user_pass", password)
            pg.click("#wp-submit")
            pg.wait_for_load_state()
            nonce = pg.evaluate(
                "fetch('/wp-admin/admin-ajax.php?action=rest-nonce').then(r=>r.text())")

            def api(method, body=None):
                return pg.evaluate(
                    """async([m,u,b,n])=>{const r=await fetch(u,{method:m,headers:{'X-WP-Nonce':n,'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});return {status:r.status,body:await r.json().catch(()=>null)}}""",
                    [method, f"/wp-json/wp/v2/pages/{page_id}?context=edit", body, nonce])

            got = api("GET")
            if got["status"] != 200:
                sys.exit(f"could not read page {page_id}: HTTP {got['status']} (wrong password?)")
            new = rewrite_page(got["body"]["content"]["raw"], catalog)
            res = api("POST", {"content": new})
            print("update", res["status"])
            if res["status"] != 200:
                sys.exit(1)
        finally:
            browser.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry", action="store_true", help="build and summarise only")
    ap.add_argument("--page", type=int, default=703, help="WordPress page id")
    args = ap.parse_args(argv)
    catalog = fetch_catalog()
    for s in catalog["sections"]:
        if s["show_id"] in SHOWS:
            print(s["show_id"], sum(len(g["songs"]) for g in s["groups"]), "songs")
    if args.dry:
        return
    _update_page(args.page, catalog)


if __name__ == "__main__":
    main()
