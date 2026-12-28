# FPP Voting — project context

Read this before making changes. It records decisions that were made
deliberately and that look arbitrary without the reasoning.

## What this is

A self-hosted replacement for the `brp-fpp-voting` plugin. Viewers of a
Raspberry Pi Christmas light show scan a QR code, browse the song list on their
phone, and vote for what plays next.

Owner: Paulin Laberge. ~100 votes a night, 1–3 concurrent voters. Three shows:
Christmas (65 songs), New Year's Eve (26 songs), Halloween (not built yet).

## Why not just fix the old plugin

The original is a thin client for `barkersrandomprojects.com`, which is a
single point of failure outside our control and is currently broken. It also
has: command injection via `shell_exec` of a value read off disk; process
management by `ps | grep` and `kill`; song identity by playlist index; a
recursive retry with a 60s sleep inside the main loop; and a real bug where
`current_song != x AND current_song_id != y` should be `OR`.

## Architecture decisions

### 1. Fully self-hosted. No third-party server.
The Pi serves the voting page itself. Public access via **Cloudflare Tunnel**
(outbound only, no port forwarding, needs a domain for a stable URL so the
printed QR code never goes stale). Local WiFi is the fallback.

### 2. song_key comes from `sequenceName`, never the playlist index or media name.
- Playlist index shifts when a song is added. That is the old plugin's stats bug.
- Media filenames are **not unique** — three 2025 Christmas entries shared one
  mp3. Keying on media would silently merge distinct songs.
- The `.fseq` is what a viewer is actually voting for.

Display titles come from `mediaName`, cleaned. Identity and display are
different jobs and different fields.

### 3. Two kinds of data, two lifetimes.
- `songs` — artist, year, **and categories** (since 2026-08-26, see section
  13). True regardless of show. Curate once.
- `show_songs` — pure playlist membership: is this song currently active in
  this show's playlist, and at what position. True only for one show.
- `votes` — append-only, timestamped. Tallies are queries, never counters.

One database, not one per show: 20 of 26 New Year's songs are also in the
Christmas playlist. Separate databases would duplicate them and drift.

Until 2026-08-25 a voter saw one show's catalogue in isolation; since then the
songs on screen follow the live playlist, not a chosen show (section 12).
Until 2026-08-26 a song's categories were also per show — "Zero" was *Rock &
Roll* at Christmas and *Dance Tunes* at New Year's, the two vocabularies kept
deliberately independent. That's gone too: see section 13.

### 4. Categories are editorial and never touched by the parser.
The parser can say a song exists; it can never say it is "Traditional".
Reconciliation is **additive and idempotent** — see `catalog/reconcile.py`.
Re-running it after curation must change nothing. A song removed from a
playlist is deactivated, not deleted, so categories and votes survive.

**An uncategorised song still appears to voters under "All".** A curation gap
must never hide a song from the people voting.

The chip vocabulary is global (section 13) — `categories` is that vocabulary,
and `Store.set_categories` refuses anything outside it: an unrecognised name
renders no chip, so the song silently vanishes from every filtered view while
still appearing under "All".

A chip with no songs behind it is a dead end a viewer can only tap to see
nothing, so the voter page asks for `list_categories(non_empty=True)` filtered
further still to tonight's live playlist, and the admin page asks for the full
vocabulary plus `category_counts()`. Counted over songs active in at least one
show, so a chip disappears once nothing carrying it is in any live playlist —
without the curated vocabulary itself ever being edited.

### 5. All FPP access goes through `fpp/adapter.py`. No exceptions.
FPP 10 ships mid-August 2026 and major releases break things. One file to fix.
Contract tests run the same assertions against every implementation, including
captured real responses.

Do **not** widen `TESTED_FPP_VERSIONS` without running the contract tests. The
old plugin declared support for versions that did not exist yet and shipped
broken to people who trusted the range.

An untested version **warns, never refuses** — `untested_version_warning()`.
Taking the show down over a version string would be a worse bug than the one
being guarded against.

MQTT wraps HTTP rather than replacing it: `MqttFppAdapter(HttpFppAdapter(...))`.
Freshness is judged on a message timestamp, not a connection callback, because
a broker that connects and then goes silent looks healthy from the connection's
side. Stale means fall back to polling — no reconnect logic, no state to rebuild.

`get_status()` never raises; everything else does. A status read failing must
not stop the show, but a vote result silently going nowhere is worse than an
error someone can see. **`unknown` is not `idle`** — the service must not close
a round on `unknown`, or a network blip discards every vote cast so far.

### 6. MQTT preferred, HTTP polling as fallback.
FPP publishes `playlist/sequence/status`, `playlist/media/title`,
`playlist_details` (with `secondsRemaining`), and accepts
`set/playlist/<name>/startPosition`. Event-driven beats the old 1 Hz busy loop.
But MQTT is optional in FPP settings, so it can never be the only path.

### 7. Voting rules
Global across the whole install since section 12, not per show — one
allowance, one cooldown, one set of rounds.
- Votes **reset every song**. Enforced by attaching votes to a `round`.
- Vote allowance is 1–3 per round, configurable. Default 3 — at 1–3 concurrent
  voters, one vote each makes the winner nearly random.
- At allowance 1, tapping a new song **moves** the vote rather than refusing it.
- Ties break toward **least-recently-played**, so low turnout rotates the
  catalogue instead of favouring whatever sorts first.
- The playing song and the last 4 played are locked.
- The winner takes over by **jumping a beat early** — `start_at_item` fires
  ~2s before the current song ends (`handover_lead_seconds`), so the winner
  starts clean at the cost of the outgoing song's last second or two, which is
  usually a fade. Paulin's call, made deliberately over the alternative of
  letting FPP advance and then cutting away from a second of the wrong song.
  If the lead-time window is missed, the service falls back to exactly that
  alternative rather than skipping the winner — a silently unplayed winner is
  the one outcome neither option may produce.

**A song chosen by hand is never overridden** (2026-12-15, seen live: a Play a
Song request was replaced a moment later by the interrupted song's winner). The
late jump happens only when the previous song had about run out *and* the new
one is what FPP would have played next (`Follower._ended_by_itself`).
Otherwise the interrupted song's votes are dropped — Paulin's call: they treat
a manual pick as a special request and tell viewers to vote again during it.

Enforced in `db/store.py`, not in the service. `cast_vote` does its
count-then-insert inside `BEGIN IMMEDIATE`, because the unique index catches an
exact double-submit but cannot catch "allowance 3, four different songs" — two
taps that both read a count of 2 and both insert. The tally, the lock set and
the tie-break are all queries over `votes`/`rounds`, never stored counters, so
they are correct after a restart with no state to rebuild.

`ensure_round`, not `open_round`: a round is started only when FPP reports a
genuinely *different* song. FPP replays the current song after every reconnect,
and opening a round per report would discard everyone's votes mid-song during
exactly the wobble the votes most need to survive.

### 8. Voter identity is a browser-held token, never an IP.
`votes.voter_hash` is an HMAC (per-install salt in `settings`) of an opaque
random token the viewer's own browser generates and keeps. Not an IP address:
behind Cloudflare Tunnel every viewer arrives from the same edge address, so
IP-derived identity would merge the whole audience into one voter and break
voting in precisely the deployment we are shipping.

It must also be **transparent to the viewer** — say in plain language on the
page what is stored. The raw token never reaches the database. Wire this up
at stage 5.

**No reset button, by deliberate choice (2026-08-25, reversing an earlier
one).** The page originally offered "Reset my voting ID," a condition Paulin
set when he first approved the token approach. It turned out to be the
easiest possible abuse vector: tap it, get a fresh identity, vote again,
bypassing the per-round allowance with no technical effort at all — easier
than anything a bot would need to do. Removing the button trades away that
original "give the viewer a way out" commitment in exchange for closing the
one-tap version of that hole; a determined person can still clear cookies or
open a private window, which is a real but meaningfully higher bar, and
proportionate to a ~100-votes-a-night show. Do **not** "fix" this by minting
a new identity automatically on every page load instead — that was floated
and rejected: reloads happen constantly and involuntarily (a phone waking
up, a backgrounded tab), so it would reset the allowance by accident for
ordinary viewers far more often than any bad actor would exploit it on
purpose, and it would also break "reload the page, still see your vote
highlighted," which depends on the same token surviving a reload.

### 9. A second, global tally sits alongside the per-round one.
`Store.tally(round_id)` (section 7) is operational: it picks what plays next,
resets every song, and is scoped to one show because a round belongs to one
show. `Store.cumulative_tally()` / `todays_tally()` / `daily_tallies()` are a
*different* thing — admin-facing analytics, added 2026-08-24 at Paulin's
request. They are deliberately **global across every show**, not per-show:
splitting them would need a non-arbitrary way to decide whose tally a vote
belongs to when a live playlist's songs straddle more than one show, and
Paulin's own call was that he cares about the total, not the split. Backed by
the same `votes` table, no new counters: `cumulative_tally` is just
`created_at >= ?` against `votes`, and "reset" (`reset_tally`) moves that
marker forward in `settings` rather than deleting anything — every vote ever
cast stays in `votes`, append-only, per the top of this file.

### 10. Voting can be paused without touching FPP or the follower.
`settings.voting_enabled` (default on) gates `POST /api/vote` and tells the
voter page to show a paused message instead of the song list. It does **not**
stop the follower, close rounds, or touch `fppd` — the show keeps playing and
rounds keep opening and closing underneath a pause exactly the way they do
when nobody happens to be voting. Pausing is a presentation and
vote-acceptance gate only, nothing structural, which is what makes it safe to
flip mid-show without disturbing anything else.

### 11. The voter page's header text and its four outbound links are
editorial, not identity. `shows.name` and `shows.note` used to render as a
small "which show is this" badge; Paulin repurposed them (2026-08-24) into
two admin-editable announcement lines — larger and smaller respectively —
that don't have to say a show name or a date at all. The four social/donate
links (own site, Google review, SCCSS donate, Instagram) are fixed content he
specified directly, not a general "admin can add arbitrary links" system —
matching this project's own bias against building generality nothing asked
for yet. Icons are inlined SVG, not fetched images, for the same reason
everything else here is self-contained: no third-party request at page load.

### 12. The app accepts any FPP playlist. A show no longer gatekeeps voting.
(2026-08-25) Originally a playlist had to name-match one of a fixed set of
`shows` before anyone could vote at all. That was the wrong shape once Paulin
wanted to point the service at whatever playlist FPP happens to be running,
built or renamed on the Pi, with no database change required to match it.
Voting is now driven entirely by what FPP reports playing, computed fresh by
the follower every tick (`Follower._tick`, `voteable_keys_from_entries`,
`Store.voteable_catalog`):

- **Voteable** = the live playlist's main section (leadIn/leadOut are already
  excluded — `parse_playlist` only ever reads `mainPlaylist`), filtered to
  entries with real media (an animation-only sequence simply has no
  `mediaName` in FPP's JSON at all — that is the only signal, and it is
  reliable), filtered again to sequences that already exist in `songs` — i.e.
  have been reconciled at some point. The currently-*playing* sequence still
  gets a minimal `songs` row auto-upserted if it has none
  (`Follower._ensure_song_catalogued`, via `catalog.parser.clean_title`), so
  `rounds.song_key`'s foreign key is always satisfiable — that does not make
  it voteable, since the media/animation filter runs first and an
  animation-only entry never reaches the database step at all.
- Nothing voteable at all -> the voter page says **"No songs to vote on at
  this time."**, not "waiting for the show" — that phrase means something
  different (FPP isn't playing a playlist at all) and reusing it would tell a
  viewer the wrong thing about what to expect.
- **`votes_per_round` / `cooldown_songs` are global settings** now
  (`Store.votes_per_round()` / `cooldown_songs()`, backed by the existing
  `settings` table — no schema migration), not columns on `shows`. One
  allowance, one cooldown, for the whole install, edited on the admin page's
  Voting card rather than per show. `shows.votes_per_round` and
  `shows.cooldown_songs` still exist on disk — no destructive migration for
  two now-unused columns — but nothing in the code reads or writes them any
  more.
- **A song's displayed categories are the union** of whatever every show that
  curates it has assigned it (`Store.voteable_catalog`). The **chip list** a
  voter sees is filtered further still, to only categories actually carried by
  tonight's voteable songs — the same "a chip with nothing behind it is a dead
  end" rule from section 4, now computed over the live playlist instead of one
  show's catalogue.
- **Rounds, votes, the locked set and the play-history tie-break are all
  global**, not scoped by show — one open round for the whole install
  (`Store.current_round()` takes no `show_id`; likewise `locked_keys()` and
  `last_played_round()`). `rounds.show_id` / `votes.show_id` stay `NOT NULL`
  in the schema and every round still records one — resolved by
  `Follower.resolve_display_show`, a majority-content-match over
  `Store.show_overlap_counts` (sticky when ambiguous, so the header does not
  flicker) — but purely as a best-guess label for the header text and visual
  theme, never as a filter anything downstream applies. Paulin's call
  (2026-08-25): the aggregate matters to him, not a per-show split, which
  sidesteps a genuine ambiguity — whose tally a vote belongs to when a live
  playlist's songs straddle more than one show — the same reasoning as
  section 9's global tally, now applied one level deeper.
- **Accepted edge case, knowingly.** Because "recently played" is now one
  shared history instead of one per former "show," a song that played at the
  very end of one season can stay locked into the start of the next if the two
  share it — real, since 20 of 26 New Year's songs are also at Christmas.
  Paulin's call: infrequent, fully under his control, and clearable by hand (a
  few real rounds on the new playlist push it back out of the cooldown
  window), which he judged simpler than resurrecting a per-show split once
  "which show" stops being a clean boundary to split by.
- `shows` still exists and still matters, just for **curation only**: its
  per-show header text (section 11's two dynamic lines) and theme, and
  `playlist_name` as the target the admin page's "Reconcile with FPP" button
  pulls against. It is never consulted to decide who can vote for what. (The
  category vocabulary moved out of `shows` entirely on 2026-08-26 — see
  section 13 — so it is no longer part of what a show curates.)

### 13. Categories are global too, not one vocabulary per show.
(2026-08-26) Section 12 made *which songs* voteable follow the live playlist
instead of a chosen show. Categories were the one thing still scoped per show
underneath that — `show_categories` was a controlled vocabulary per show, and
a song's category assignment lived on `show_songs`, so the same song could
carry different tags at Christmas and at New Year's ("Zero" was *Rock & Roll*
at one and *Dance Tunes* at the other, deliberately, per the original design
in section 3). That fell apart once voting stopped caring which show a
playlist "belonged to": a song shared between two playlists (20 of 26 New
Year's songs are also at Christmas) could show a New Year's-only chip like
*Countdown* while playing on a completely different night, which read as a
bug even though it was working as designed. Paulin's diagnosis and his call:
**"one set of categories, which get applied regardless of the theme or
playlist chosen"** — categories are a fact about a song, like artist or year,
not about which night it happens to be playing.

- **One global `categories` table** (name, sort_order) replaces
  `show_categories`. **`songs.categories`** (a JSON array, same shape as
  before) replaces `show_songs.categories` — categories moved from the
  "true only for one show" bucket to the "true regardless of show" bucket in
  section 3's own terms. `Store.set_category_vocabulary()` /
  `list_categories()` / `category_counts()` all lost their `show_id`
  parameter; `Store.set_categories(key, categories)` assigns a song's
  categories once, not per show.
- **`show_songs` keeps its other job** — `active` and `playlist_index`,
  i.e. "is this song currently in this show's playlist" — unchanged. It lost
  `categories` and `source` (the curated/suggested/needs_review distinction),
  both now meaningless once a song's categories don't depend on which show
  reconciled it in.
- **`catalog/reconcile.py` lost its category-suggestion machinery
  entirely** — `CATEGORY_ALIASES` and `suggest_from_other_shows` existed only
  to propose a song's categories in a newly-reconciled show by borrowing them
  from another show that already had it curated. Global categories make that
  whole mechanism unnecessary: a song curated once already has its
  categories, in every show, with nothing to suggest or borrow.
  `reconcile()` now tracks membership only (added/reactivated/deactivated/
  unchanged) and takes no `valid_categories` argument.
  `Store.sync_show()` fills in `Report.needs_review` itself afterward, by
  checking which of the just-synced songs have empty `songs.categories` —
  reconcile() itself has no view of categories at all any more.
- **The consolidated vocabulary is a one-time computed merge, not a fresh
  design pass.** The old Christmas (10) and New Year's (8) vocabularies were
  unioned, "Rock" folded into "Rock & Roll" (the same idea under two names —
  the same rename `CATEGORY_ALIASES` used to bridge before), landing on 14
  categories; every song's new global categories are the union of whatever it
  carried under each show it was curated in. Paulin's call: keep
  *Not-So-Christmasy* even though it now shows up outside Christmas contexts
  too ("an issue, but a small one in the scheme of things") — reviewing and
  correcting the merged result by hand is expected and fine, not a sign the
  merge did something wrong.
- **A live database migrates itself, once, on first connection with the new
  code** (`db/connection.py`, schema version 1 -> 2) — computed from
  whatever is *actually* in that database's `show_categories`/
  `show_songs.categories` at migration time, not a hardcoded copy of the
  vocabulary above, so a database that had already drifted from `metadata.py`
  (an admin-page edit since) migrates its own real state rather than this
  code's snapshot of it. Old `show_songs.categories`/`.source` and the whole
  `show_categories` table are left in place, unread, on a migrated database —
  same "no destructive migration" precedent as `shows.votes_per_round` from
  section 12 — while a **fresh install's `schema.sql` never creates them at
  all**, since there is nothing left for them to do. One real bug caught
  writing this migration: `sqlite3`'s `executescript()` implicitly commits
  any open transaction before running (a DDL-auto-commit historical quirk),
  which silently broke the migration's own `BEGIN IMMEDIATE` atomicity the
  first time it ran against a realistic multi-show database — fixed by using
  plain `execute()` for the `CREATE TABLE`/`ALTER TABLE` instead, still
  inside the explicit transaction.
- **Accepted trade, knowingly.** Halloween was designed (section 4's original
  wording) to have its own vocabulary sharing nothing with Christmas — Scary /
  Spooky / Funny, structurally incapable of leaking a chip onto the Christmas
  page. A global vocabulary gives that up: every category exists in one flat
  list available to every song, everywhere, and a Halloween-tagged song
  playing at Christmas would show its Halloween chip too if such a song ever
  existed. In practice the non-empty-chip filter (section 4) already limits
  how often this is visible — a chip only shows at all when some currently
  *voteable* song carries it — but the vocabularies are no longer
  structurally isolated the way section 4 originally promised. Paulin's call,
  accepted the same session he asked for the redesign.

### 14. A song can be manually excluded from voting, and deleted once it is.
(2026-08-27) Paulin noticed `show_songs.active` on a song (e.g. 300 Violin
Orchestra showing "inactive") and assumed toggling it would stop the song
being voted on. It would not — since section 12, voteability never looks at
`show_songs.active` at all; that column is now purely Reconcile's own
bookkeeping ("was this in the last playlist I synced against") and the
admin song table's display filter. A song still sitting in the live FPP
playlist stays fully voteable regardless of what `show_songs.active` says.

That gap prompted two real, separate needs: stopping a specific song from
being voted on even while it's still live in the playlist, and cleaning up
a junk/duplicate entry that never played. One new mechanism covers both:

- **`songs.excluded`** — a manual, global boolean, checked directly by
  `Store.voteable_catalog`. Set it and the song stops being voteable on the
  very next follower tick, independent of whether it's still in the FPP
  playlist, still active in some show's `show_songs`, or anything else.
  `Store.set_excluded(key, bool)` is the write path; the admin page's Songs
  table carries a checkbox per row.
- **`Store.delete_song(key)`** permanently removes a song, but only when
  both are true: it is already `excluded` (a deliberate safety fence, not a
  technical requirement — a song with zero votes *right now* can still be
  about to get its first one, so requiring exclusion first means a human
  already took it out of rotation before anything permanent happens), and it
  has zero `rounds`/`votes` referencing it. The second condition isn't
  optional either way — `rounds.song_key`/`votes.song_key` have no `ON
  DELETE CASCADE` (deliberately, see schema.sql), so the database would
  refuse the delete regardless; the explicit check exists only to turn that
  into a clear message instead of a raw `IntegrityError`. `show_songs` and
  `song_aliases` *do* cascade — a song with no vote history has nothing
  else worth keeping either.
- The admin Songs table's Delete button only appears once a row is
  excluded, and the server is the actual gate either way — the button
  existing is not a promise the delete will succeed.

### 15. The public Playlists page on laberge.christmas reads from `/api/catalog`.
(2026-10-20) The website's Playlists page used to be a hand-typed list. It now
fetches `GET /api/catalog` from this service (public, read-only, unauthenticated
like `/api/state`, `Cache-Control: max-age=60`) and draws it in the browser —
the same event-feed-is-an-optimisation shape as everywhere else here: the list
already sitting in the page's HTML is the **fallback**, and the script only
replaces it when the fetch succeeds, so an unreachable Pi never blanks the page.

- **Source of truth for "which songs":** `show_songs.active` per show (what each
  show's playlist contains), minus `songs.excluded` — **not** tonight's live FPP
  playlist. This page is a catalogue of everything each show plays, not what is
  on now (Paulin: "all possible songs"). Sections are keyed by `show_id`
  (`christmas`, `nye`); the page's headings and intro text stay editable in
  WordPress, and the script fills `<div data-fppvote-show="<show_id>">`.
- **`songs.primary_category`** (schema v4) is the one heading a song is filed
  under on that page. A song may carry many categories in the app (they still
  drive the voter page's chips); the public page shows each song **once**.
  It must be one of `PAGE_CATEGORIES` (`db/connection.py` — the page's own
  headings plus the New Year's ones; *Instrumental* and *New this year* are
  deliberately not eligible) **and** one the song carries. The v3->v4 migration
  seeds it only where a song has exactly one eligible category; a song with
  two or more is left NULL for a human to choose in `/admin` (tagged "pick page
  heading") and shows under "More songs" until then, so a curation gap never
  hides a song. `set_categories` keeps it consistent: it clears a primary the
  song no longer carries and auto-picks when only one candidate remains.
- **"(2026)" marker** = the song carries the existing *New this year* category.
  The year printed is the show *season* year (`playlist_catalog`): it rolls over
  in July, so New Year's week in early January still prints the year the season
  started. No second place to maintain it.
- **CORS** (`Config.cors_origins`, `FPPVOTE_CORS_ORIGINS`): `GET` only, no custom
  headers, default `https://laberge.christmas` + `www`. The admin routes need
  `X-Admin-Token`, a custom header, so a page on those origins cannot call them
  — `test_cors_allows_the_website_for_get_only` pins that.
- **The fallback lists in the page's HTML go stale** as songs are added; refresh
  them with `python tools/refresh_playlist_fallback.py` (`--dry` to preview). It
  rewrites only the two `data-fppvote-show` boxes and the "annotated (YEAR)"
  sentence of WordPress page 703, logging in through Playwright because the host
  refuses plain-HTTP logins. Not run automatically; Paulin runs it (e.g. before
  Christmas).
- Page headings use the app's category names (*Rock & Roll*, *Sing-Along*,
  *Kids & Movies*, *Not-So-Christmasy*), not the old hand-typed wording.

### 16. FPP 9.3 re-bases the running playlist when a jump omits `repeat`.
(2026-12-01, found live. **Verified after the fix:** with `repeat` sent as true,
FPP kept `count 65` and file-numbered indexes through a backward and a forward
jump, so the re-basing below happened only with the old repeat-less call; the
translation is now a safety net that computed offset 0 in both live tests, and
the fresh-reload path has run only on the laptop fake.)
Original finding: `Start Playlist At Item N` on a running playlist makes
item N the new item 1 of the *running* list, and every later item number counts
from there — after a jump to file item 39, FPP's status read `index 1 / count
27` (65 - 38). The old `_play` sent the *file* position, so the second and later
vote winners landed on the wrong song (a vote for file item 26 played the last
song of the tail). FPP returns OK and logs nothing, so the service never
noticed; it also sent no `repeat`, which defaulted off. Fix:
`Follower._runtime_target` translates file position -> FPP numbering from
`ShowStatus.position`/`item_count` (new, from `current_playlist.index/count`);
a winner that sits *before* the running list's start triggers `fresh=True` (stop,
0.4s, start) so FPP reloads the whole file. Jumps now pass `repeat` (kept on)
and `scheduleProtected`. `FakeFppAdapter(rebase_on_jump=True)` models the quirk;
`tests/test_rebase.py` fails without the translation. FPP-Control-Mobile's
vendored `fpp/` has *not* been re-synced with these changes (VENDORED.md).

### 17. Votes are placed by FPP's running order, not the saved playlist file.
(2026-12-05) `All_Xmas_Songs` runs with FPP's "Randomize: once at load"
(`random: 1`), and Paulin wants any playlist setting to work. FPP shuffles in
memory; "Start Playlist At Item N" and the status index both count in that
shuffled order (FPP 9.3 `Playlist.cpp`), so saved-file positions played the
wrong song. `Follower._play` now reads `GET /api/fppd/playlist/config`
(`adapter.get_running_playlist`) at the moment of the jump, never cached, and
passes that list's own `repeat` flag: a mismatched flag makes FPP reload
instead of jumping. A winner missing from the running list (started partway
through) triggers stop + start at item **1**, then a jump; starting cold at
item N trims the list and then shuffles the remainder. If FPP will not report
the running list, section 16's file-position translation is the fallback. The
saved file still decides *what* is voteable; the running list also orders the
voter page's "Playing order" sort (read once per round). Verified live on the Pi
2026-12-05: a forward and a backward vote jump both played the winner from a
shuffled list, order and repeat unchanged; the response is captured in
`tests/fixtures/captured/`.

### 18. From FPP 10.3, an item number is a row of the SAVED playlist.
(2026-12-27, `fpp10` branch. Read from FPP's source, then verified on the test
FPP, 10.6: a vote handover on a shuffled and on an in-order playlist, and 12
Play-a-Song jumps, all played the right song. Five songs, HTTP only: MQTT and
the scheduler have not been tried on 10.) Sections 16 and 17 hold only up to FPP
10.2. FPP 10.3 rewrote `Playlist::Play`: "Start Playlist At Item N" is now row N
of the saved file (lead-in included) even when Randomize has shuffled the
running list; FPP plays that row, then reshuffles the rest, and no longer trims
the list. Sending the running position, as 9.3 needs, plays the wrong song with
no error. `jumps_by_saved_row(version)` in `fpp/adapter.py` is the one switch,
asked at each jump via `adapter.items_are_saved_rows()`, so the same code runs
on both. The status index and `/api/fppd/playlist/config` still use the running
order, so "Playing order" and "next song" are unaffected.
- Known limit: if a playlist's rows are inserted, removed or reordered while it
  is playing, FPP 10 keeps the old rows until it reloads, so a jump can miss.
- FPP 10's optional pause between songs reports `current_sequence` as "Global
  Pause"; `parse_status` drops it so it never opens a round.
- `pluginInfo.json` on this branch sends FPP 10 installs to `fpp10`. Set it back
  to `main` when the branch is merged.
- **The test FPP (192.168.0.171) carries the show's own config.** It was found
  with E1.31 output to three live controllers and MultiSync both on. Check both
  are off before starting any playlist there.

## Reliability is the actual feature

The viewers already like the old broken app. The win is that this one keeps
working. Prefer boring and observable over clever: systemd over `ps | grep`,
a health endpoint, structured logs, and graceful degradation when FPP is
unreachable — the playlist should just keep playing.

Ship a **venv inside the plugin folder**. Do not touch system packages; FPP's
Python enforces PEP 668 externally-managed environments.

## Build order

1. ~~Catalog parser + reconciler~~ **done, tested**
2. ~~Database layer~~ **done, tested** — `db/connection.py`, `db/store.py`,
   `tools/init_db.py`. All SQL lives in `store.py`; nothing above it writes
   any. `reconcile()` stays pure and in-memory — the store is only the
   load/save boundary around it, which is why idempotence is still testable
   without a database.
3. ~~FPP adapter~~ **done, tested** — `fpp/http.py`, `fpp/mqtt.py`,
   `fpp/fake.py`, contract tests in `tests/test_adapter.py`.
   **Caveat that matters:** the canned responses are CONSTRUCTED from FPP's
   documented shapes, not captured from the Pi. Run
   `tools/capture_fpp.py --host <pi>` and commit the result; until then
   `test_captured_responses_are_present` xfails and a green suite means only
   that the parsing is self-consistent. `start_at_item` over HTTP is the least
   verified call in the project — if votes tally but nothing changes song,
   start there.
4. ~~Service — FastAPI, rounds, votes, WebSocket~~ **done, tested** —
   `service/config.py`, `follower.py`, `server.py`. Handlers are sync `def` so
   FastAPI's threadpool meets the store's thread-local connections; the
   follower is an async task that offloads each pass with `asyncio.to_thread`.
   The header's show label is a best guess at which catalogue the live
   playlist's songs mostly belong to (see section 12) — no admin toggle, right
   after a restart, and no playlist-name matching any more either. FPP keeps
   playlists as `~/media/playlists/<name>.json` and refers to them without the
   suffix; `normalise_playlist_name` still forgives the suffix and case for the
   playlist-entries cache, since underscores, spaces and hyphens are all
   meaningful in a real name, but nothing gates on a name match today. The module
   is `server.py`, never `app.py`: a submodule named `app` shadows the package
   `__getattr__` that builds the ASGI app, and uvicorn then fails with
   "'module' object is not callable" at the first request.
5. ~~Wire `web/static/vote.html` to live data~~ **done, tested** — the page
   fetches `/api/state`, subscribes to `/ws`, and posts votes. Its embedded
   copy of the catalogue is gone, so chips and categories now follow the
   database without anyone editing the file. The WebSocket is the fast path and
   polling is the fallback, the same shape as MQTT over HTTP in the adapter:
   the event feed is an optimisation, never the only way to be right. The show
   picker and vote-allowance controls are gone — both follow the server now.
   `tests/test_vote_page.py` checks the page without a browser: every id the
   script reaches for exists, every URL it calls is a real route.
6. ~~Admin page — reconciliation, category assignment, settings~~ **done,
   tested** — `/admin`, backed by `/api/admin/*` in `server.py`. Every write
   goes through an existing `Store` method (`update_show`, `set_categories`,
   `set_category_vocabulary`, `set_display_override`, `set_song_metadata`,
   `sync_show`); the admin routes add no SQL of their own. Reconcile pulls
   the show's playlist straight from the adapter's `get_playlist` and runs it
   through the same `reconcile()` every seed script uses — additive,
   idempotent, never touching a category a human already set. Gated by
   `FPPVOTE_ADMIN_TOKEN` (`X-Admin-Token` header): empty by default, which is
   what every laptop run gets since nothing else is listening, but **must be
   set before the Cloudflare Tunnel goes up** — an admin page with no auth
   sitting on a public tunnel is a real hole, not a laptop-only convenience
   like the rest of the defaults in this file. `tests/test_admin.py` and
   `tests/test_admin_page.py` follow the same pattern as stage 5's tests: the
   backend against `FakeFppAdapter`, the page checked without a browser.
7. ~~Package as an FPP plugin~~ **packaged, not yet installed on a Pi** —
   `pluginInfo.json`, `menu.inc`, `scripts/fpp_install.sh` and friends at the
   repo root, per FPP's own plugin spec
   (github.com/FalconChristmas/fpp-plugin-Template). `srcURL` is
   `github.com/PLLaberge/New-FPP-Voting` — that repo is what FPP `git clone`s
   on install, so this repo's root now doubles as the plugin's root. Deploying
   it and standing up the Cloudflare Tunnel are in `docs/DEPLOY.md`, written as
   steps for Paulin to run — this is the one stage that needed the real Pi,
   which nothing here has access to.

   `scripts/` was FPP's before it was ours: the plugin spec reserves that name
   for lifecycle hooks (`fpp_install.sh`, `fpp_uninstall.sh`, `preStart.sh`,
   `postStart.sh`, `preStop.sh`, `postStop.sh`), so this project's own dev
   tooling — `init_db.py`, `build_catalog.py`, `capture_fpp.py` — moved to
   `tools/` to get out of the way, rather than fighting FPP for the name.

   `fpp_install.sh` creates the venv **inside the git-managed plugin
   directory** (`$PLUGINDIR/New-FPP-Voting/venv`), per the "ship a venv"
   decision above, and installs a `systemd` unit (`deploy/fppvote.service.template`)
   pointed at it — `Restart=on-failure` is the actual mechanism behind
   "systemd over `ps | grep`". `fppvote.db` lives outside that directory, in
   `$MEDIADIR/plugindata/New-FPP-Voting/`, so an uninstall — which deletes the
   plugin directory — cannot take vote history or curated categories with it.

   `preStart.sh`/`preStop.sh`/`postStop.sh` are deliberate no-ops rather than
   the `systemctl start/stop` the official plugin guidelines otherwise
   recommend: this service exists specifically to keep taking votes through an
   `fppd` hiccup, and tying its lifecycle to `fppd`'s restarts would silently
   undo that every time a playlist reloads. `postStart.sh` only self-heals —
   starts the unit if it is not already running — which is a no-op against an
   already-running service.

   `menu.inc` links to the running service by absolute `http://` URL rather
   than a PHP page, since the plugin has no PHP UI of its own — FPP renders
   any `menu.inc` entry beginning `http(s)://` as a plain external link
   instead of routing it through `plugin.php`. FPP's Status menu points
   straight at `/admin` (2026-08-25) rather than the voter page — Paulin
   wanted one admin-facing entry point from FPP, not two voting-related
   links. The voter page's URL lives inside `/admin` instead
   (`#voterPageLink`), not anywhere in FPP's own menu.

   **Still open, and Paulin's call, not something to guess at:** the domain
   for the tunnel. `docs/DEPLOY.md` is written generically
   (`vote.yourdomain.com`) until one is chosen.

Stages 1–6 run entirely on a laptop against `FakeFppAdapter`. No Pi needed.

## Companion plugin: FPP-Control-Mobile

A second, separate plugin (`github.com/PLLaberge/FPP-Control-Mobile`, design
settled 2026-08-28) — a phone-sized controller for FPP's Player-Mode
dashboard. It is fully independent: its own repo, service, systemd unit, port
(8001), venv. It never opens `fppvote.db`.

The only thing this repo owes it is **`GET /api/leader`** — the current
round's front-runner as `{title, votes, round_id}`, read-only and
unauthenticated like `/api/state`. `Store.leader()` computes it with the same
ordering as `winner()` so the line a viewer reads matches the song that would
actually take over; nulls when no round is open or nobody has voted yet.
Nothing in *this* repo consumes it — it exists only so the controller can show
a "most votes" line without parsing the whole state payload for two fields.

If FPP-Control-Mobile ever gains "play this song next", it will need a *write*
here too (a `force-winner` override endpoint) — deliberately deferred, see
that repo's `CLAUDE.md`.

## Future enhancements

- **Restore button on `/admin`** (Paulin, 2026-12-28). Restoring a backup today
  means SSH: stop the service, swap `fppvote.db` without leaving the old `-wal`
  and `-shm` behind, fix ownership, start. The button should take an uploaded
  backup, check it first (integrity, schema version not newer than the code),
  and snapshot the current database before replacing it.

- **Plugin icon for FPP 10's Plugin Manager** (Paulin, 2026-12-28; same item in
  FPP-Control-Mobile, so design the two as a pair). FPP 10 shows `icon.png` from
  the plugin repo's root, 128x128 or 256x256; no code needed. Plugins without
  one get their initials. `iconURL` in `pluginInfo.json` (a
  raw.githubusercontent.com link) is only the fallback. Source: FPP's
  `PLUGININFO_FORMAT.md`.

- **Matrix messages and song titles** (Paulin, 2026-12-28). Two projects, no
  plugin (Paulin's preference over Matrix Scroller), both proven by hand that
  day on FPP 9.3 and both "ugly", so the look needs design work:
  1. *Random messages during the show*: "Scan the QR code", "Donate to the Food
     Bank", "Tune to 99.7" at random intervals. FPP has no random timer, so a
     script on MasterFPP picks a message (never the same twice running) and
     sends it, only while the show playlist is playing; FPP's scheduler starts
     it with Run Script. Still to get from Paulin: wording, how often, how long,
     songs never to interrupt.
  2. *Current song title on P5*: title from `now_playing.title` in this app's
     `/api/state`.

  How: `POST http://<matrix>/api/command` with `{"command": "Overlay Model
  Effect", "args": ["LED Panels", "Enabled", "Text", "#FFFFFF", "FreeSansBold",
  "18", "false", "Center", "20", "30", "TUNE TO\n99.7 FM"]}`. After the colour
  and font: size, anti-alias, position, scroll speed, seconds, text.
  - Send it to the remotes that drive the panels, not the master: P10
    192.168.0.100 (96x64) and P5 192.168.0.101 (256x160). Both name the model
    `LED Panels`. DejaVu fonts are not on them; FreeSansBold is.
  - Seconds apply only to `Center`; `Right to Left` scrolls once, then clears.
  - Don't send a message while another is showing: FPP then doesn't switch the
    overlay off by itself. `Overlay Model State` / `Disabled` clears it.
  - P5 is a PocketBeagle that struggled with 40fps songs; prefer still text.
  - Ideas for the look: colour, two-tone layouts, a picture with a real QR code.

- **FPP 11: use POST, not GET, to stop a playlist** (noted 2026-12-28).
  FPP 10.3 deprecated state-changing GET routes and FPP 11 will require POST.
  Here it is one call: `/api/playlists/stop` in `HttpFppAdapter.start_at_item`
  (`fresh=True`). FPP-Control-Mobile has more. The POST form arrived in 10.3, so
  change it only once no player on 9.x is in use, or fall back to GET. FPP 11
  is expected around summer 2027 (8, 9 and 10 each came out in August or
  September), so do this in spring 2027 and test against the 11 betas.
- **Upgrading all controllers to 10.6**: checklist in `docs/FPP10_UPGRADE.md`.
- **Keep voting to people at the show** (in reserve: not needed now, build only
  if remote voting becomes a problem; Paulin 2026-12-28,
  from Remote Falcon's geofence). Options: ask the phone for its location (needs
  the https address, adds a permission prompt, some viewers will refuse), or a
  short code shown on a matrix (the preferred one: no permission prompt).
- **FPP plugins Paulin wants to try on 10.6** (2026-12-28, none tried yet):
  Audio Leveler (works with FPP's Normalize), MultiSync Volume (master's volume
  also controls remotes that play music), PulseMesh (show audio on visitors'
  phones; uploads the songs to pulsemesh.io, needs an account), Santa Tracker
  (on P5; mind its CPU). Try them on the test FPP first, one at a time.

## Known data issues (real, in Paulin's playlists)

- ~~6 songs have no artist, 23 have no release year~~ **resolved** (that was the
  2026-08-15 starting point; Paulin has filled them in). In the 2026-12-28
  backup every real song has an artist, and only two have no year: *The Movie
  Medley* and *Toccata and Fugue (Paranormal Remix)*. The other 19 blank rows
  are lighting-only sequences the follower added when they played, not songs.
  `year=None` still means "needs review" and sorts last.
- Two *Carol of the Bells* sequences shorten to the same display title. They
  are distinguished by artist (Monique Danielle / David Foster). A third is
  the Star Wars Imperial March mashup.
- FPP truncates long media filenames mid-word. The parser repairs these only
  when unambiguous and flags the rest rather than guessing.
- ~~`300-violin-orchestra` was tagged **Instrumental** at Christmas when that
  was a New Year's chip only~~ **resolved** (2026-08-24, while categories were
  still per show). Christmas gained its own Instrumental chip and all five of
  its instrumental tracks carried it: 300 Violin Orchestra, Christmas Eve /
  Sarajevo 12/24, First Snow, Carol of the Bells (Foster) and Wizards in
  Winter. It was the only out-of-vocabulary assignment in either playlist at
  the time.
- ~~`music-box-dancer-radio-version` was Instrumental at New Year's but not at
  Christmas~~ **resolved** the same way — an oversight, tagged at both,
  bringing Christmas to six instrumentals. This whole class of bug — a song
  disagreeing with itself about being an instrumental depending on which show
  it played at — is now **structurally impossible** rather than merely
  fixed-and-tested: categories went global on 2026-08-26 (section 13), so
  there is only one categories list per song, not one per show, and nothing
  to disagree. `test_a_song_cannot_disagree_with_itself_about_being_instrumental`
  documents the guarantee.

## Conventions

- Python 3.11+, FastAPI, vanilla JS. No build step, no npm on the Pi.
- `pytest` from the repo root. Tests must pass before a commit.
- Never commit `*.db` — the database is generated.
