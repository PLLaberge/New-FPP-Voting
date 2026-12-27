"""
FakeFppAdapter — a scripted show with no Raspberry Pi anywhere.

This is what makes stages 4 to 6 buildable on a laptop. It is not a stub that
returns canned values: it holds a real playlist, advances through it, wraps at
the end, and honours start_at_item, so the service exercises the same code path
it will use against a real FPP.

Time is explicit. tick() advances the show rather than the wall clock, which
means a test can play a whole 65-song night in a millisecond and get exactly
the same sequence of rounds every run. Nothing here sleeps.

go_offline() simulates FPP being unreachable. That path matters more than the
happy one — 'the playlist should just keep playing' is the actual feature, and
this is how it gets tested.
"""
from __future__ import annotations

import random
from dataclasses import replace

from .adapter import (
    STATUS_IDLE, STATUS_PLAYING, UNREACHABLE, FppError, PlaylistEntry,
    RunningPlaylist, ShowStatus, jumps_by_saved_row,
)


class FakeFppAdapter:
    """A playable in-memory FPP."""

    def __init__(self, playlists: dict[str, list[PlaylistEntry]] | None = None,
                 *, version: str = "9.5", playing: str | None = None,
                 rebase_on_jump: bool = False, randomize: bool = False,
                 seed: int = 1):
        # FPP's "Randomize: once at load": shuffled when the playlist loads,
        # kept across jumps, and item numbers count in the shuffled order.
        self.randomize = randomize
        self._rng = random.Random(seed)
        self._order: list[PlaylistEntry] | None = None
        # FPP 9.3 (observed on the Pi, 2026-12-01): "Start Playlist At Item N"
        # on a running playlist makes item N the new item 1 of the running
        # list, and later item numbers count from there. Off by default so
        # older tests keep the simple model; the handover tests turn it on.
        self.rebase_on_jump = rebase_on_jump
        self.offset = 0              # items dropped from the front of the list
        self.repeat = True
        self.playlists = playlists or {}
        self._version = version
        self.offline = False
        self.commands: list[tuple[str, int]] = []   # every start_at_item, for asserts

        self.playlist_name: str | None = None
        self.position = 0            # 0-based index into the playlist
        self.elapsed = 0.0
        self.status = STATUS_IDLE

        if playing:
            self.start_at_item(playing, 1)

    # ------------------------------------------------------- test controls
    def go_offline(self) -> None:
        """FPP stops answering. get_status degrades; everything else raises."""
        self.offline = True

    def go_online(self) -> None:
        self.offline = False

    def tick(self, seconds: float) -> None:
        """Advance the show, rolling into the next song as often as needed."""
        if self.status != STATUS_PLAYING:
            return
        remaining = float(seconds)
        while remaining > 0:
            entry = self.current_entry()
            if entry is None:
                return
            left = entry.duration_seconds - self.elapsed
            if remaining < left:
                self.elapsed += remaining
                return
            remaining -= left
            self._advance()

    def play_to_end_of_song(self) -> None:
        """Finish the current song exactly, landing on the next one."""
        entry = self.current_entry()
        if entry is not None:
            self.tick(entry.duration_seconds - self.elapsed)

    def stop(self) -> None:
        self.status = STATUS_IDLE
        self.elapsed = 0.0

    # -------------------------------------------------------------- internals
    def _entries(self) -> list[PlaylistEntry]:
        if self._order is not None:
            return self._order[self.offset:]
        return [e for e in self.playlists.get(self.playlist_name or "", [])
                if e.enabled][self.offset:]

    def current_entry(self) -> PlaylistEntry | None:
        entries = self._entries()
        if not entries or not 0 <= self.position < len(entries):
            return None
        return entries[self.position]

    def _advance(self) -> None:
        entries = self._entries()
        self.elapsed = 0.0
        # Wraps rather than stopping: an FPP show playlist repeats all evening,
        # and a fake that halted after one pass would never exercise the
        # cooldown window rolling over.
        self.position = (self.position + 1) % len(entries) if entries else 0

    # --------------------------------------------------------------- adapter
    def version(self) -> str:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        return self._version

    def get_status(self) -> ShowStatus:
        if self.offline:
            return UNREACHABLE
        entry = self.current_entry()
        if entry is None or self.status != STATUS_PLAYING:
            return ShowStatus(status=STATUS_IDLE, playlist_name=self.playlist_name,
                              sequence_name=None, media_title=None,
                              media_artist=None, seconds_elapsed=0.0,
                              seconds_remaining=0.0, seconds_total=0.0)
        return ShowStatus(
            status=STATUS_PLAYING,
            playlist_name=self.playlist_name,
            sequence_name=entry.sequence_name,
            media_title=entry.media_name,
            media_artist=None,
            seconds_elapsed=self.elapsed,
            seconds_remaining=max(0.0, entry.duration_seconds - self.elapsed),
            seconds_total=entry.duration_seconds,
            position=self.position + 1,
            item_count=len(self._entries()),
            repeat=self.repeat,
        )

    def list_playlists(self) -> list[str]:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        return sorted(self.playlists)

    def get_playlist(self, name: str) -> list[PlaylistEntry]:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        if name not in self.playlists:
            raise FppError(f"no such playlist: {name!r}")
        return list(self.playlists[name])

    def get_running_playlist(self) -> RunningPlaylist | None:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        if self.status != STATUS_PLAYING:
            return None
        return RunningPlaylist(
            tuple(replace(e, index=i)
                  for i, e in enumerate(self._entries(), start=1)),
            repeat=self.repeat)

    def items_are_saved_rows(self) -> bool:
        return jumps_by_saved_row(self.version())

    def _jump_to_saved_row(self, playlist: str, index: int) -> None:
        """FPP 10.3+: `index` is a row of the saved file whatever is running,
        nothing is trimmed, and Randomize plays that row then a new shuffle."""
        rows = self.playlists[playlist]
        if not 1 <= int(index) <= len(rows):
            raise FppError(f"item {index} is out of range")
        first = rows[int(index) - 1]
        loaded = [e for e in rows if e.enabled]
        if self.randomize:
            rest = [e for e in loaded if e is not first]
            self._rng.shuffle(rest)
            loaded = [first] + rest
        self._order, self.offset = loaded, 0
        self.position = loaded.index(first)

    def start_at_item(self, playlist: str, index: int, *,
                      repeat: bool | None = None, schedule_protected: bool = True,
                      fresh: bool = False) -> None:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        if playlist not in self.playlists:
            raise FppError(f"no such playlist: {playlist!r}")
        self.commands.append((playlist, index))
        self.fresh_calls = getattr(self, "fresh_calls", 0) + (1 if fresh else 0)
        self.repeat = repeat is not False
        running_same = (self.status == STATUS_PLAYING
                        and self.playlist_name == playlist and not fresh)
        base = self.offset if running_same else 0
        self.playlist_name = playlist
        self.offset = 0
        if self.items_are_saved_rows():
            self._jump_to_saved_row(playlist, index)
            self.elapsed = 0.0
            self.status = STATUS_PLAYING
            return
        if self.randomize:
            if not running_same:
                # As FPP 9.3: starting at item N from cold trims to N first,
                # then shuffles what is left.
                loaded = [e for e in self.playlists[playlist]
                          if e.enabled][max(0, int(index) - 1):]
                self._rng.shuffle(loaded)
                self._order, index = loaded, 1
                base = 0
        else:
            self._order = None
        # index is 1-based, in the numbering of the running list.
        if self.rebase_on_jump:
            enabled = [e for e in self.playlists[playlist] if e.enabled]
            if not 1 <= int(index) <= len(enabled) - base:
                raise FppError(f"item {index} is out of range")
            self.offset = base + int(index) - 1
            self.position = 0
        else:
            self.position = max(0, int(index) - 1)
        self.elapsed = 0.0
        self.status = STATUS_PLAYING


def from_catalog(playlists: dict[str, list[tuple]], **kwargs) -> FakeFppAdapter:
    """Build a fake from (sequence, media, 'mm:ss') tuples — the same shape the
    playlist fixtures already use, so a test show is one call away."""
    def seconds(text):
        total = 0.0
        for part in str(text).split(":"):
            total = total * 60 + float(part or 0)
        return total

    built = {
        name: [PlaylistEntry(sequence_name=seq, media_name=media,
                             duration_seconds=seconds(length), enabled=True,
                             index=i)
               for i, (seq, media, length) in enumerate(entries, start=1)]
        for name, entries in playlists.items()
    }
    return FakeFppAdapter(built, **kwargs)
