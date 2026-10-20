# laberge.christmas — Website Guide

How to keep the website up to date. Short on purpose. For the voting app
itself see `USER_GUIDE.md`.

---

## What is where

All page text lives **in WordPress** (wp-admin → Pages). Nothing about the
pages is stored in this repo or on the Pi. The one exception is the song
lists on the Playlists page, which come from the voting app.

| Page | Notes |
|---|---|
| Home | Banner, four icons, slideshow. The theme draws the slideshow above the page; don't add a second. |
| Videos | Standard blocks. |
| Playlists | Intro text and headings are yours to edit. Song lists come from the voting app. |

The old pages are still there as **drafts**, with addresses ending `-old`
(Home, Videos, Playlists). Trash them whenever you like. Pages "28" and "665"
(older leftovers) can only be trashed from wp-admin.

To see a page's ID: hover over its title in wp-admin → Pages ("ID: 703"), or
read `post=…` in the address bar when editing. Playlists is 703.

## Editing small things yourself (do this)

Open the page in wp-admin and use the normal editor: typos, sentences,
links, dates. Click **Save**/**Update**.

**Careful with:**
- **Playlists page** — edit the intro and headings freely. Do **not** touch
  the two song boxes (Custom HTML blocks) or the script block at the bottom.
  The script is what loads the live lists.
- **Home page** — change words freely; moving or deleting blocks disturbs
  the layout.

**Undo:** the **Settings** panel (top-right icon) → **Page** tab →
**Revisions**. The row only appears once a page has been saved with a change
at least twice. If something goes wrong with the Playlists script, ask
Claude.

## How the Playlists page works

1. The page loads and shows the song lists stored in the page.
2. A script then fetches the live catalogue from
   `https://songvote.ca/api/catalog` and replaces those lists. Visitors see
   the live lists whenever the Pi is reachable.
3. If the Pi or tunnel is down, the stored lists stay on screen — a stale
   page is better than an empty one.

So the WordPress editor shows only the stored lists; the browser shows the
live ones. That is normal.

**To change the song lists, use `/admin` on songvote.ca** (USER_GUIDE §2.12):
add or remove songs, set each song's **Playlists page** heading, give new
songs the *New this year* category for the "(2026)" tag. Changes show on the
website within about a minute.

## Refreshing the stored lists

The stored (fallback) lists go stale as songs are added. Refresh them from the
live catalogue — suggested: once the list settles, shortly before Christmas.
In an Ubuntu terminal:

```bash
cd ~/projects/"FPP Voting"
.venv/bin/python tools/refresh_playlist_fallback.py --dry     # preview only
.venv/bin/python tools/refresh_playlist_fallback.py           # does it
```

It asks for the WordPress password with a hidden prompt (nothing shows as you
type). Success prints `update 200`. It changes only the two song boxes and the
"annotated (YEAR)" sentence on page 703.

It needs the Playwright browser. If it fails with a missing-library error, or
`No module named playwright`, ask Claude to set the browser up again.

## When to ask Claude

- New sections, columns, pages or menu items.
- Anything touching the Playlists script or song boxes.
- Bulk changes across several pages.
- Anything the editor won't do. (The old SiteOrigin pages ignored edits made
  by script, so some problems are hard to diagnose by hand.)

Claude needs the WordPress admin password for each such session and does not
keep it. **Never paste the password into the chat**; run commands with the
hidden-prompt method above, and change the password afterwards if it was ever
exposed.

## Longer term

The plan is a native rebuild on Cloudflare Pages. First check whether the
`laberge.christmas` domain registration is bundled with the Funio hosting
account. `labergeassociates.com` editing is a separate, still-broken issue.
