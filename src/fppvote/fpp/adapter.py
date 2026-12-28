"""
Every single call into FPP goes through this module. Nothing else in the
codebase may talk to FPP directly.

Why: FPP 10 ships mid-August 2026, and major FPP releases have a track record
of moving things. When that happens we want one file to fix, not a search
across the whole service. The old plugin scattered FPP calls inline through
both its Python and its PHP, which is part of why it is hard to repair.

Three implementations are planned:

  HttpFppAdapter  - polls /api/fppd/status. Always works. The safe default.
  MqttFppAdapter  - subscribes to falcon/player/<host>/... Event driven, so no
                    1 Hz busy loop and a faster reaction on song change.
                    MQTT is optional in FPP settings, so this can never be
                    the only path.
  FakeFppAdapter  - replays a scripted show from a fixture. Lets the whole
                    application be built and tested with no Raspberry Pi.

Contract tests live in tests/test_adapter.py and run the same assertions
against every implementation, including captured real FPP responses. Upgrading
FPP and running the suite tells you in seconds whether anything moved.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class FppError(RuntimeError):
    """FPP could not be reached, or answered with something unusable.

    get_status() never raises this — it degrades to status='unknown' instead,
    because a status read failing must not stop the show. The other calls do
    raise it: they are triggered by an admin action or a vote result, where
    silently doing nothing would be worse than an error the caller can log.
    """


@dataclass(frozen=True)
class PlaylistEntry:
    """One item in an FPP playlist."""
    sequence_name: str
    media_name: str | None
    duration_seconds: float
    enabled: bool
    index: int                 # position in the playlist; runtime use only


@dataclass(frozen=True)
class RunningPlaylist:
    """The playlist as FPP holds it in memory right now. With Randomize on,
    this order differs from the saved file, and it is the one FPP's item
    numbers count in. Each entry's `index` is that item number."""
    entries: tuple[PlaylistEntry, ...]
    repeat: bool | None = None


@dataclass(frozen=True)
class ShowStatus:
    """A snapshot of what FPP is doing right now."""
    status: str                # 'idle' | 'playing' | 'stopping' | 'unknown'
    playlist_name: str | None
    sequence_name: str | None  # maps to song_key via the catalog
    media_title: str | None
    media_artist: str | None   # FPP reads ID3 tags; may fill catalog gaps
    seconds_elapsed: float
    seconds_remaining: float
    seconds_total: float
    # FPP's own numbering of the playlist it is running right now: 1-based
    # position and item count. NOT the same as the position in the playlist
    # file after a "Start Playlist At Item" jump — FPP 9.3 re-bases the running
    # list so the jumped-to item becomes 1 (see Follower._runtime_target).
    position: int | None = None
    item_count: int | None = None
    repeat: bool | None = None

    @property
    def is_playing(self) -> bool:
        return self.status == "playing"


@runtime_checkable
class FppAdapter(Protocol):
    """The complete surface we depend on. Keep it small."""

    def version(self) -> str:
        """FPP version string, e.g. '9.5'. Used to warn on untested releases."""
        ...

    def get_status(self) -> ShowStatus:
        """Current playback state. Must never raise; return status='unknown'
        if FPP is unreachable so the service degrades instead of dying."""
        ...

    def list_playlists(self) -> list[str]:
        ...

    def get_playlist(self, name: str) -> list[PlaylistEntry]:
        """Read a playlist. Source of truth for which songs are live."""
        ...

    def get_running_playlist(self) -> RunningPlaylist | None:
        """The loaded playlist in running order, or None if nothing is loaded."""
        ...

    def items_are_saved_rows(self) -> bool:
        """What start_at_item's number counts on the FPP answering right now;
        see jumps_by_saved_row. Raises FppError if FPP will not say."""
        ...

    def start_at_item(self, playlist: str, index: int, *,
                      repeat: bool | None = None, schedule_protected: bool = True,
                      fresh: bool = False) -> None:
        """Jump to a playlist position — how a vote result gets played.

        `index` is 1-based in whatever numbering FPP is *currently* using for
        the running playlist (see ShowStatus.position). `repeat` keeps looping
        on (None = on: a show that stops after a vote is worse than one that
        loops). `fresh` stops the running playlist first so FPP reloads the
        whole list from its file — the only way to reach an item that a
        previous jump re-based out of the running list."""
        ...


# Versions we have actually tested against. Do not widen this without running
# the contract tests; the old plugin declared open-ended support for versions
# that did not exist yet, and shipped broken to people who trusted it.
TESTED_FPP_VERSIONS = ("8.0", "9.0", "9.5", "10.6")

# Status values a ShowStatus may carry. 'unknown' means we could not reach FPP,
# which is different from knowing it is idle — the service must not close an
# open round on 'unknown', or a momentary network blip discards live votes.
STATUS_IDLE = "idle"
STATUS_PLAYING = "playing"
STATUS_STOPPING = "stopping"
STATUS_UNKNOWN = "unknown"

UNREACHABLE = ShowStatus(
    status=STATUS_UNKNOWN, playlist_name=None, sequence_name=None,
    media_title=None, media_artist=None,
    seconds_elapsed=0.0, seconds_remaining=0.0, seconds_total=0.0,
)


def major_minor(version: str) -> str:
    """'9.5.1' -> '9.5'. FPP ships patch releases that change nothing we use."""
    parts = str(version).strip().lstrip("vV").split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else (parts[0] if parts else "")


def jumps_by_saved_row(version: str) -> bool:
    """Does "Start Playlist At Item N" mean row N of the SAVED playlist file?

    Through FPP 10.2, N counts in the list as FPP is running it (shuffled by
    Randomize). From 10.3, N is a row of the saved file, lead-in included; FPP
    plays that row next and reshuffles the rest. Read from the source of each
    release's Playlist.cpp (FileRowToPosition). FPP reports no error either
    way, so the wrong choice just plays the wrong song.
    """
    try:
        major, minor = (int(p) for p in (major_minor(version) + ".0").split(".")[:2])
    except ValueError:
        return False
    return (major, minor) >= (10, 3)


def untested_version_warning(version: str | None) -> str | None:
    """A sentence for the log and the health endpoint, or None if it is fine.

    A warning, never a refusal: telling Paulin his FPP is untested is useful,
    but refusing to run on the strength of a version string would take the show
    down over a number. FPP 10 ships mid-August 2026 and this is how we find
    out — followed by running the contract tests, which is the actual check.
    """
    if not version:
        return ("FPP version unknown — cannot tell whether this release is "
                "one the contract tests have run against.")
    if major_minor(version) in TESTED_FPP_VERSIONS:
        return None
    return (f"FPP {version} has not been tested against this plugin "
            f"(tested: {', '.join(TESTED_FPP_VERSIONS)}). Run the contract "
            f"tests in tests/test_adapter.py against a capture from this Pi "
            f"before trusting it for a show.")
