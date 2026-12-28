# Moving every controller to FPP 10.6

Written 2026-12-28 from FPP's 10.0-10.6 release notes and a read of each
controller. Nothing here has been run yet. If a newer 10.x is out, read its
notes first. Do this after the season (last show night is about Dec 31).

**Use 10.6 or later.** 10.5 could run the lights ahead of the music, mostly on
BeagleBone Blacks. 10.3 and later carry an important PHP security fix.

## What there is

| Controller | Address | Board | Now | How |
|---|---|---|---|---|
| MasterFPP | 192.168.0.182 | Pi 4 | 9.3, 32-bit | Re-flash, `Pi64` image |
| YardMaster | 192.168.0.184 | Pi 3 B+ | 9.3, 32-bit | Re-flash, `Pi64` image |
| RobotFPP | 192.168.0.180 | Pi 2 (rev 1.1) | 9.3 | In place, or re-flash with the `Pi` image (32-bit only) |
| LeftDriveway | 192.168.0.126 | BeagleBone Black | 9.3 | In place (`BBB`) |
| InfinityMirrors | 192.168.0.92 | BeagleBone Black | 9.3 | In place (`BBB`) |
| Garage | 192.168.0.99 | BeagleBone Black | 9.3 | In place (`BBB`) |
| Boulevard | 192.168.0.82 | BeagleBone Black | 9.3 | In place (`BBB`) |
| P10 | 192.168.0.100 | BeagleBone Black | 9.3 | In place (`BBB`) |
| P5 | 192.168.0.101 | PocketBeagle | 9.3 | In place (`BBB`) |
| LeftSideYard | 192.168.0.89 | BeagleBone Black | 10.4 | Normal update: About, Manual Update |
| Test-FPP-10x | 192.168.0.171 | Pi 3 B | 10.6 | Done |

The Falcon F16 controllers (.94, .95, .96) are not FPP and are not affected.

## Remotes, before they are put away

Do one simple one first (Garage has the least on it), check it, then the rest.

1. Download a backup from the remote's own web page to the PC. That backup is
   settings only; sequences are copied again from the master or xLights.
2. Bring it fully up to date on 9.x first (About, Manual Update). FPP asks for
   this before the jump to 10.
3. About, Upgrade OS, pick `10.6_2026-12b` for the board. It takes a long time.
   Do not cut the power.
4. If it doesn't come back after the reboot, power-cycle it once. FPP's notes
   say some boards need this.
5. File Manager, Uploads: delete the `.fppos` file.
6. Check: version 10.6, still in Remote mode, right IP address and time zone,
   outputs/panels unchanged, sequences present.
7. Run Display Testing with the lights still connected, then one sequence from
   the master. This is the reason to do it before packing up.
8. MultiSync page: untick any sync type it wasn't using before.

RobotFPP: 32-bit Pi. Reboot whenever FPP asks, so the PHP fix is applied.

## MasterFPP, last

Finish the 10.6 tests first (MQTT, scheduler and Extend, Cloudflare tunnel) and
merge `fpp10` to `main` in both repos (set `pluginInfo.json` back to `main`).

Copy off the Pi before flashing. **Use a new SD card and keep the old one
untouched**; putting it back is the undo.

- FPP settings backup, plus sequences, music, playlists, scripts and images
- Voting database, made with SQLite's backup command (not the 9.3 button)
- `/home/fpp/media/plugindata/` for both apps
- `/etc/cloudflared/config.yml` and `/home/fpp/.cloudflared/` (tunnel login)
- Admin tokens: `sudo systemctl cat fppvote fppctl`

Those last two are secrets: keep them off GitHub and out of email.

Afterwards: restore settings, install the two plugins, restore the database,
tokens and tunnel, then check MQTT (the broker is on this Pi), the schedule, a
vote handover, Play a Song, and both public addresses.

**Not reinstalling:** BigButtons (the control app replaced it). MatrixTools on
P10 is optional; the planned matrix messages do not need it.

## Afterwards: song volume

Use File Manager's **Normalize** in place of MP3Gain. It stores a volume per
song and leaves the file alone. The setting lives on the player that plays the
song (`config/media_gain.json`), so a remote with its own music needs it too.
Start from the original files where MP3Gain did harm: Normalize cannot repair
those.
