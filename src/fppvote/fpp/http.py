"""
HttpFppAdapter — polls FPP's REST API. Always available, so it is the default
and the fallback under MQTT.

Field names are read DEFENSIVELY, through _first(), which tries several keys
and takes whichever exists. That is not sloppiness, it is the point of this
file: FPP has renamed fields across releases, and a KeyError at 7pm on a show
night is the failure this whole module exists to prevent. An unrecognised field
degrades to None and the show carries on.

The precise key names below come from FPP's documented API and are the most
likely thing in this project to be wrong. Run tools/capture_fpp.py against
the real Pi and drop the result into tests/fixtures/captured/ — the contract
tests then check this parsing against what FPP actually said, which is the only
verification that counts.
"""
from __future__ import annotations

import logging
import time
from urllib.parse import quote

import httpx

from .adapter import (
    STATUS_IDLE, STATUS_PLAYING, STATUS_STOPPING, STATUS_UNKNOWN, UNREACHABLE,
    FppError, PlaylistEntry, RunningPlaylist,
    ShowStatus, jumps_by_saved_row,
)

log = logging.getLogger(__name__)

# FPP's numeric status codes. 4 is 'paused', which we report as playing on
# purpose: the current song is still the current song, and reporting idle would
# make the service close the round and discard everyone's votes over a pause.
_NUMERIC_STATUS = {
    0: STATUS_IDLE,
    1: STATUS_PLAYING,
    2: STATUS_STOPPING,
    3: STATUS_STOPPING,
    4: STATUS_PLAYING,
}


def _first(payload: dict, *names, default=None):
    """First key present with a non-empty value. Order is preference order."""
    for name in names:
        if name in payload:
            value = payload[name]
            if value not in (None, "", []):
                return value
    return default


def _seconds(value) -> float:
    """Accept 214, '214.5', or FPP's 'mm:ss' / 'hh:mm:ss' strings."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        if ":" in text:
            total = 0.0
            for part in text.split(":"):
                total = total * 60 + float(part or 0)
            return total
        return float(text)
    except ValueError:
        return 0.0


def parse_status(payload: dict) -> ShowStatus:
    """Turn an /api/fppd/status body into a ShowStatus. Pure, so the contract
    tests can run it straight against a captured response."""
    raw = _first(payload, "status", default=None)
    name = str(_first(payload, "status_name", default="") or "").lower()

    if isinstance(raw, int) and raw in _NUMERIC_STATUS:
        status = _NUMERIC_STATUS[raw]
    elif "play" in name:
        status = STATUS_PLAYING
    elif "stopping" in name:
        status = STATUS_STOPPING
    elif "paus" in name:
        status = STATUS_PLAYING          # see _NUMERIC_STATUS
    elif "idle" in name or "stop" in name:
        status = STATUS_IDLE
    else:
        status = STATUS_UNKNOWN

    playlist = _first(payload, "current_playlist_name", "current_playlist")
    if isinstance(playlist, dict):
        playlist = _first(playlist, "playlist", "name")

    elapsed = _seconds(_first(payload, "seconds_played", "seconds_elapsed",
                              "time_elapsed"))
    remaining = _seconds(_first(payload, "seconds_remaining", "time_remaining"))

    cp = payload.get("current_playlist")
    cp = cp if isinstance(cp, dict) else {}

    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    sequence = _first(payload, "current_sequence", "sequence_filename",
                      "current_sequence_filename")
    # FPP 10's optional pause between songs reports itself as a sequence called
    # "Global Pause". It is not a song, and must not open a round.
    pause = payload.get("global_pause")
    if isinstance(pause, dict) and pause.get("active"):
        sequence = None

    rep = _int(payload.get("repeat_mode"))
    return ShowStatus(
        position=_int(cp.get("index")) or None,
        item_count=_int(cp.get("count")) or None,
        repeat=None if rep is None else bool(rep),
        status=status,
        playlist_name=playlist or None,
        sequence_name=sequence,
        media_title=_first(payload, "current_song_title", "media_title", "title"),
        media_artist=_first(payload, "current_song_artist", "media_artist",
                            "artist"),
        seconds_elapsed=elapsed,
        seconds_remaining=remaining,
        seconds_total=elapsed + remaining,
    )


def parse_playlist(payload) -> list[PlaylistEntry]:
    """Turn an /api/playlist/<name> body into entries.

    Disabled entries are kept, not dropped: `enabled` is reported so the
    reconciler can deactivate a song rather than have it silently vanish, which
    would take its categories and vote history with it.
    """
    before = 0          # FPP's item numbers count the lead-in's rows first
    if isinstance(payload, dict):
        items = _first(payload, "mainPlaylist", "playlist", "entries", default=[])
        lead_in = payload.get("leadIn")
        before = len(lead_in) if isinstance(lead_in, list) else 0
    else:
        items = payload or []

    entries = []
    for index, item in enumerate(items, start=before + 1):
        if not isinstance(item, dict):
            continue
        sequence = _first(item, "sequenceName", "sequence_name", "sequence")
        if not sequence:
            continue          # a media-only entry is not something to vote for
        entries.append(PlaylistEntry(
            sequence_name=sequence,
            media_name=_first(item, "mediaName", "media_name", "media"),
            duration_seconds=_seconds(_first(item, "duration", "durationSeconds",
                                             "length")),
            enabled=bool(_first(item, "enabled", default=1)),
            index=index,
        ))
    return entries


def parse_running_playlist(payload) -> RunningPlaylist | None:
    """Turn an /api/fppd/playlist/config body into the running order.

    FPP numbers items across leadIn + mainPlaylist + leadOut, so main entries
    start after the lead-in. Every item is counted, including ones without a
    sequence, or the numbers after them would be off by one. Only the main
    section is returned: nothing else is ever a vote winner. An idle FPP
    answers with just a status envelope, which is None here.
    """
    if not isinstance(payload, dict):
        return None
    main = payload.get("mainPlaylist")
    if not isinstance(main, list) or not main:
        return None
    lead_in = payload.get("leadIn")
    before = len(lead_in) if isinstance(lead_in, list) else 0
    entries = []
    for index, item in enumerate(main, start=before + 1):
        if not isinstance(item, dict):
            continue
        nested = item.get("sequence")
        nested = nested if isinstance(nested, dict) else {}
        sequence = (_first(item, "sequenceName", "sequence_name")
                    or _first(nested, "sequenceName"))
        if not sequence:
            continue
        entries.append(PlaylistEntry(
            sequence_name=sequence,
            media_name=_first(item, "mediaName", "media_name"),
            duration_seconds=_seconds(_first(item, "duration")),
            enabled=bool(_first(item, "enabled", default=1)),
            index=index,
        ))
    repeat = payload.get("repeat")
    return RunningPlaylist(
        tuple(entries),
        repeat=bool(repeat) if isinstance(repeat, (bool, int)) else None)


class HttpFppAdapter:
    """Talks to FPP over its REST API."""

    def __init__(self, base_url: str = "http://localhost", *,
                 client: httpx.Client | None = None, timeout: float = 2.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # Injected for tests (httpx.MockTransport) and reused otherwise so a
        # 1 Hz poll is not opening a fresh TCP connection every second.
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------------------------------------------------------------- calls
    def _get(self, path: str):
        try:
            response = self._client.get(f"{self.base_url}{path}",
                                        timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except Exception as exc:                      # noqa: BLE001
            raise FppError(f"GET {path} failed: {exc}") from exc

    def version(self) -> str:
        for path, keys in (("/api/system/info", ("Version", "version",
                                                 "fppd_version")),
                           ("/api/fppd/status", ("version", "fppd_version"))):
            try:
                payload = self._get(path)
            except FppError:
                continue
            if isinstance(payload, dict):
                found = _first(payload, *keys)
                if found:
                    return str(found)
        raise FppError("FPP did not report a version")

    def get_status(self) -> ShowStatus:
        """Never raises — an unreachable FPP degrades to status='unknown'.

        This is the one call that runs constantly, and the whole reliability
        story rests on it: the playlist keeps playing whether or not we can see
        it, so a failure here is logged and shrugged off rather than raised.
        """
        try:
            payload = self._get("/api/fppd/status")
        except FppError as exc:
            log.warning("FPP status unavailable, degrading to unknown: %s", exc)
            return UNREACHABLE
        try:
            return parse_status(payload if isinstance(payload, dict) else {})
        except Exception:                             # noqa: BLE001
            log.exception("FPP status could not be parsed; payload keys: %s",
                          sorted(payload) if isinstance(payload, dict) else type(payload))
            return UNREACHABLE

    def list_playlists(self) -> list[str]:
        payload = self._get("/api/playlists")
        names = []
        for item in payload or []:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                found = _first(item, "name", "playlist")
                if found:
                    names.append(str(found))
        return names

    def get_playlist(self, name: str) -> list[PlaylistEntry]:
        # Playlist names contain spaces and apostrophes ("New Year's 2026").
        return parse_playlist(self._get(f"/api/playlist/{quote(name, safe='')}"))

    def get_running_playlist(self) -> RunningPlaylist | None:
        return parse_running_playlist(self._get("/api/fppd/playlist/config"))

    def items_are_saved_rows(self) -> bool:
        # Asked each time, not cached: FPP can be upgraded under a running
        # service, and this is only called when something is about to jump.
        return jumps_by_saved_row(self.version())

    def start_at_item(self, playlist: str, index: int, *,
                      repeat: bool | None = None, schedule_protected: bool = True,
                      fresh: bool = False) -> None:
        """Jump to a playlist position — how a vote result gets played.

        Args to FPP: name, item (1-based), repeat, ifNotRunning,
        scheduleProtected. Verified on the Pi (FPP 9.3, 2026-12-01) to work —
        but `item` counts in the RUNNING list's own numbering, which a previous
        jump re-bases (the caller translates; see Follower._runtime_target).
        Before 2026-12-01 this sent only [name, item]: repeat then defaulted to
        off, and the next jump landed on the wrong song.

        `fresh` stops the running playlist first (0.4s gap, like FPP-Control-
        Mobile's switch) so FPP reloads the full list from its file.
        """
        try:
            if fresh:
                self._client.get(f"{self.base_url}/api/playlists/stop",
                                 timeout=self.timeout).raise_for_status()
                time.sleep(0.4)
            response = self._client.post(
                f"{self.base_url}/api/command",
                json={"command": "Start Playlist At Item",
                      "args": [playlist, str(int(index)),
                               "false" if repeat is False else "true",
                               "false",
                               "true" if schedule_protected else "false"]},
                timeout=self.timeout,
            )
            response.raise_for_status()
        except Exception as exc:                      # noqa: BLE001
            raise FppError(
                f"could not start {playlist!r} at item {index}: {exc}") from exc
