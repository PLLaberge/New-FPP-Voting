"""
The public Playlists page on laberge.christmas: each song filed under one
"primary" category, grouped per show, served by GET /api/catalog.

Covers the schema 3 -> 4 migration, the Store rules that keep primary_category
honest, the catalogue grouping itself, and the endpoint (including the narrow
CORS permission the website's script depends on).
"""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from fppvote.db import Store, connect, migrate, schema_version
from fppvote.fpp import from_catalog
from fppvote.service import Config, create_app
from tests.conftest import christmas_rows, curate_nye, sync_nye
from tests.fixtures.playlists import CHRISTMAS


# ------------------------------------------------------------------ migration
def test_migration_seeds_primary_only_where_there_is_no_choice(db_path):
    store = Store.open(db_path)
    store.create_show("christmas", "Christmas", "Christmas")
    store.set_category_vocabulary(["Traditional", "Contemporary", "Instrumental"])
    for key, cats in {"one": ["Traditional", "Instrumental"],
                      "two": ["Traditional", "Contemporary"], "none": []}.items():
        store.upsert_song(key, key.title(), key)
        store.set_categories(key, cats)
    conn = store.db.connection
    conn.execute("ALTER TABLE songs DROP COLUMN primary_category")
    conn.execute("UPDATE schema_meta SET value = '3' WHERE key = 'version'")
    store.close()

    reopened = connect(db_path)
    assert migrate(reopened) == 4 and schema_version(reopened) == 4
    got = {r["song_key"]: r["primary_category"]
           for r in reopened.execute("SELECT song_key, primary_category FROM songs")}
    # "Instrumental" is not a page heading, so "one" has exactly one candidate.
    assert got == {"one": "Traditional", "two": None, "none": None}


# ------------------------------------------------------------- Store rules
def _clean_song(store):
    """A song with no categories, so no earlier curation leaks into the test."""
    key = next(s.key for s in store.list_songs())
    store.set_categories(key, [])
    return key


def test_a_single_page_category_becomes_the_primary_automatically(curated):
    key = _clean_song(curated)
    curated.set_categories(key, ["Pop"])
    assert curated.get_song(key).primary_category == "Pop"


def test_two_candidates_leave_the_primary_for_a_human(curated):
    key = _clean_song(curated)
    curated.set_categories(key, ["Traditional", "Contemporary"])
    assert curated.get_song(key).primary_category is None
    curated.set_primary_category(key, "Contemporary")
    assert curated.get_song(key).primary_category == "Contemporary"


def test_the_primary_survives_unrelated_category_edits(curated):
    key = _clean_song(curated)
    curated.set_categories(key, ["Traditional", "Contemporary"])
    curated.set_primary_category(key, "Contemporary")
    curated.set_categories(key, ["Traditional", "Contemporary", "Instrumental"])
    assert curated.get_song(key).primary_category == "Contemporary"


def test_removing_the_primary_category_clears_or_reassigns_it(curated):
    key = _clean_song(curated)
    curated.set_categories(key, ["Traditional", "Contemporary"])
    curated.set_primary_category(key, "Contemporary")
    curated.set_categories(key, ["Traditional"])
    assert curated.get_song(key).primary_category == "Traditional"


def test_a_primary_the_song_does_not_carry_is_refused(curated):
    key = _clean_song(curated)
    curated.set_categories(key, ["Traditional"])
    with pytest.raises(ValueError, match="does not carry"):
        curated.set_primary_category(key, "Pop")
    with pytest.raises(ValueError, match="not a Playlists-page"):
        curated.set_primary_category(key, "Instrumental")


# ------------------------------------------------------------- the catalogue
def _by_heading(catalog, show_id):
    section = next(s for s in catalog["sections"] if s["show_id"] == show_id)
    return {g["category"]: g["songs"] for g in section["groups"]}


def test_each_song_appears_once_under_its_primary_heading(curated):
    songs = curated.list_songs()
    a, b = songs[0].key, songs[1].key
    curated.set_categories(a, ["Traditional", "Contemporary"])
    curated.set_primary_category(a, "Traditional")
    curated.set_categories(b, ["Traditional", "Contemporary"])
    curated.set_primary_category(b, "Contemporary")
    groups = _by_heading(curated.playlist_catalog(), "christmas")
    titles = [s["title"] for songs in groups.values() for s in songs]
    # Two distinct songs legitimately share the title "Carol of the Bells", so
    # count songs rather than comparing distinct titles.
    assert len(titles) == len(curated.list_songs())
    assert curated.get_song(a).display_title in [s["title"] for s in groups["Traditional"]]
    assert curated.get_song(b).display_title in [s["title"] for s in groups["Contemporary"]]


def test_headings_follow_vocabulary_order_with_other_last(curated):
    key = next(s.key for s in curated.list_songs())
    curated.set_categories(key, [])
    headings = [g["category"] for g in
                curated.playlist_catalog()["sections"][0]["groups"]]
    assert headings[-1] == "Other"
    page_order = [c for c in curated.list_categories() if c in headings]
    assert headings[:-1] == page_order


def test_a_song_that_left_the_playlist_is_left_out(curated):
    rows = christmas_rows()
    gone = rows[0]["key"]
    curated.sync_show("christmas", rows[1:])
    shown = [s["title"] for sec in curated.playlist_catalog()["sections"]
             for g in sec["groups"] for s in g["songs"]]
    assert curated.get_song(gone).display_title not in shown
    assert len(shown) == len(rows) - 1


def test_excluded_song_is_hidden_but_the_rest_stay(curated):
    keys = [s.key for s in curated.list_songs()]
    curated.set_excluded(keys[0], True)
    shown = [s["title"] for sec in curated.playlist_catalog()["sections"]
             for g in sec["groups"] for s in g["songs"]]
    assert curated.get_song(keys[0]).display_title not in shown
    assert len(shown) == len(keys) - 1


def _flagged(cat):
    return {s["title"] for sec in cat["sections"] for g in sec["groups"]
            for s in g["songs"] if s["new"]}


def test_new_this_year_songs_are_marked_and_the_year_rolls_over_in_july(curated):
    key = _clean_song(curated)
    before = _flagged(curated.playlist_catalog(today=date(2026, 12, 30)))
    curated.set_categories(key, ["New this year", "Pop"])
    cat = curated.playlist_catalog(today=date(2026, 12, 30))
    assert cat["season_year"] == 2026
    assert _flagged(cat) - before == {curated.get_song(key).display_title}
    assert curated.playlist_catalog(today=date(2027, 1, 2))["season_year"] == 2026
    assert curated.playlist_catalog(today=date(2027, 7, 1))["season_year"] == 2027


def test_a_song_in_two_shows_appears_in_both_sections(curated):
    sync_nye(curated)
    curate_nye(curated)
    cat = curated.playlist_catalog()
    assert {s["show_id"] for s in cat["sections"]} == {"christmas", "nye"}


# ------------------------------------------------------------------ endpoint
def _app(store, **config):
    fpp = from_catalog({"P": list(CHRISTMAS)})
    return create_app(Config(db_path=store.db.path, poll_seconds=3600, **config),
                      store=store, adapter=fpp)


def test_catalog_endpoint_is_public_and_cached(curated):
    with TestClient(_app(curated, admin_token="secret")) as c:
        r = c.get("/api/catalog")     # no admin token: it must be public
        assert r.status_code == 200
        assert "max-age" in r.headers["cache-control"]
        assert r.json()["sections"][0]["show_id"] == "christmas"


def test_cors_allows_the_website_for_get_only(curated):
    with TestClient(_app(curated)) as c:
        ok = c.get("/api/catalog", headers={"Origin": "https://laberge.christmas"})
        assert ok.headers["access-control-allow-origin"] == "https://laberge.christmas"
        other = c.get("/api/catalog", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in other.headers
        preflight = c.options("/api/admin/categories", headers={
            "Origin": "https://laberge.christmas",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "x-admin-token"})
        assert preflight.status_code == 400   # admin writes are not cross-origin


def test_admin_can_set_the_primary_category(curated):
    key = next(s.key for s in curated.list_songs())
    curated.set_categories(key, ["Traditional", "Contemporary"])
    with TestClient(_app(curated)) as c:
        r = c.put(f"/api/admin/songs/{key}", json={"primary_category": "Contemporary"})
        assert r.status_code == 200
        assert r.json()["primary_category"] == "Contemporary"
        assert r.json()["page_choices"] == ["Traditional", "Contemporary"]
        bad = c.put(f"/api/admin/songs/{key}", json={"primary_category": "Pop"})
        assert bad.status_code == 400
        cleared = c.put(f"/api/admin/songs/{key}", json={"primary_category": None})
        assert cleared.json()["primary_category"] is None


# --- tools/refresh_playlist_fallback.py ------------------------------------

def _tool():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "refresh_playlist_fallback",
        Path(__file__).resolve().parents[1] / "tools" / "refresh_playlist_fallback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fallback_refresh_rewrites_only_the_song_boxes():
    tool = _tool()
    catalog = {"season_year": 2026, "sections": [
        {"show_id": "christmas", "groups": [
            {"category": "Crooners", "songs": [
                {"title": "Rock & Roll Tune", "artist": "A", "new": True}]},
            {"category": "Other", "songs": [{"title": "Odd", "artist": "", "new": False}]}]},
        {"show_id": "nye", "groups": [
            {"category": "Other", "songs": [{"title": "Solo", "artist": "B", "new": False}]}]},
    ]}
    page = ('<p>intro annotated (2025).</p><div data-fppvote-show="christmas">\nold\n</div>'
            '<h2>x</h2><div data-fppvote-show="nye">\nold\n</div><script>keep</script>')
    out = tool.rewrite_page(page, catalog)
    assert "old" not in out and "<script>keep</script>" in out
    assert "<li>Rock &amp; Roll Tune - A (2026)</li>" in out
    assert "<p><strong>More songs</strong></p>" in out        # mixed section
    nye = out.split('data-fppvote-show="nye">')[1]
    assert "<strong>" not in nye.split("</div>")[0]            # lone "Other" has no heading
    assert "annotated (2026)" in out
    assert tool.rewrite_page(out, catalog) == out               # idempotent


def test_fallback_refresh_refuses_a_page_without_the_boxes():
    import pytest
    with pytest.raises(ValueError):
        _tool().rewrite_page("<p>nothing</p>", {"season_year": 2026, "sections": [
            {"show_id": "christmas", "groups": []}, {"show_id": "nye", "groups": []}]})
