"""FPP 9.3 re-bases the running playlist on every "Start Playlist At Item".

Observed on the real Pi, 2026-12-01: after a jump to file item 39 FPP reported
index 1 / count 27, and a later "item 26" (Mele Kalikimaka in the file) played
the 26th song of that tail instead. FakeFppAdapter(rebase_on_jump=True) models
that, so these tests fail on the old follower and pass on the fix.
"""
import pytest

from fppvote.catalog.parser import slugify
from fppvote.fpp import from_catalog
from fppvote.service.follower import Follower
from fppvote.service.config import Config

from tests.test_service import CHRISTMAS, PLAYLIST   # the 65-song fixture


@pytest.fixture
def rig(curated, db_path):
    curated.update_show("christmas", playlist_name=PLAYLIST)
    fpp = from_catalog({PLAYLIST: list(CHRISTMAS)}, rebase_on_jump=True)
    fpp.start_at_item(PLAYLIST, 1)
    cfg = Config(db_path=db_path, handover_lead_seconds=2.0, poll_seconds=3600)
    return Follower(curated, fpp, cfg), fpp, curated


def test_every_jump_lands_on_the_winner_even_after_a_rebase(rig, curated):
    follower, fpp, store = rig
    keys = [slugify(e.sequence_name) for e in fpp.playlists[PLAYLIST]]
    # winners far apart and in both directions — forward, backward, forward
    for want in (keys[39], keys[25], keys[10], keys[50]):
        follower.tick()
        rnd = store.current_round()
        store.cast_vote(rnd.round_id, "voter-a", want)
        left = fpp.get_status().seconds_remaining
        fpp.tick(left - 1.0)                 # inside the 2s lead window
        follower.tick()
        assert slugify(fpp.get_status().sequence_name) == want, want


def test_repeat_stays_on_after_a_jump(rig):
    follower, fpp, store = rig
    follower.tick()
    rnd = store.current_round()
    store.cast_vote(rnd.round_id, "voter-a", slugify(fpp.playlists[PLAYLIST][20].sequence_name))
    fpp.tick(fpp.get_status().seconds_remaining - 1.0)
    follower.tick()
    assert fpp.repeat is True


def test_a_winner_before_the_running_list_triggers_a_fresh_reload(rig):
    follower, fpp, store = rig
    fpp.start_at_item(PLAYLIST, 40)          # re-bases: items 1..39 now unreachable
    follower.tick()
    want = slugify(fpp.playlists[PLAYLIST][4].sequence_name)    # file item 5
    store.cast_vote(store.current_round().round_id, "voter-a", want)
    fpp.tick(fpp.get_status().seconds_remaining - 1.0)
    follower.tick()
    assert slugify(fpp.get_status().sequence_name) == want
    assert fpp.fresh_calls == 1


# ------------------------------------------------------------ Randomize on
def _vote_and_hand_over(follower, fpp, store, want):
    follower.tick()
    store.cast_vote(store.current_round().round_id, "voter-a", want)
    fpp.tick(fpp.get_status().seconds_remaining - 1.0)
    follower.tick()


@pytest.fixture
def shuffled(curated, db_path):
    fpp = from_catalog({PLAYLIST: list(CHRISTMAS)}, randomize=True)
    fpp.start_at_item(PLAYLIST, 1)
    cfg = Config(db_path=db_path, handover_lead_seconds=2.0, poll_seconds=3600)
    return Follower(curated, fpp, cfg, sleep=lambda _s: None), fpp, curated


def _keys(entries):
    return [slugify(e.sequence_name) for e in entries]


def test_winners_play_from_a_shuffled_playlist(shuffled):
    follower, fpp, store = shuffled
    saved = _keys(fpp.playlists[PLAYLIST])
    assert _keys(fpp.get_running_playlist().entries) != saved
    for want in (saved[39], saved[25], saved[10], saved[50]):
        _vote_and_hand_over(follower, fpp, store, want)
        assert slugify(fpp.get_status().sequence_name) == want, want
    assert getattr(fpp, "fresh_calls", 0) == 0     # never needed a restart


def test_a_truncated_shuffled_list_is_reloaded_then_jumped(shuffled):
    follower, fpp, store = shuffled
    fpp.start_at_item(PLAYLIST, 60, fresh=True)    # only 6 songs loaded
    loaded = set(_keys(fpp.get_running_playlist().entries))
    want = next(k for k in _keys(fpp.playlists[PLAYLIST]) if k not in loaded)
    _vote_and_hand_over(follower, fpp, store, want)
    assert slugify(fpp.get_status().sequence_name) == want
    assert len(fpp.get_running_playlist().entries) == len(CHRISTMAS)


def test_playing_order_follows_the_shuffle(shuffled):
    follower, fpp, _store = shuffled
    follower.tick()
    running = _keys(fpp.get_running_playlist().entries)
    shown = list(follower.state.voteable_keys)
    assert shown == [k for k in running if k in set(shown)]


def test_without_the_running_list_the_saved_position_is_used(rig):
    follower, fpp, store = rig
    fpp.get_running_playlist = lambda: None
    want = _keys(fpp.playlists[PLAYLIST])[30]
    _vote_and_hand_over(follower, fpp, store, want)
    assert slugify(fpp.get_status().sequence_name) == want


# ------------------------------------------- FPP 10.3+: numbers are saved rows
@pytest.fixture(params=[True, False], ids=["randomize", "in-order"])
def fpp10(request, curated, db_path):
    fpp = from_catalog({PLAYLIST: list(CHRISTMAS)}, version="10.6",
                       randomize=request.param)
    fpp.start_at_item(PLAYLIST, 1)
    cfg = Config(db_path=db_path, handover_lead_seconds=2.0, poll_seconds=3600)
    return Follower(curated, fpp, cfg, sleep=lambda _s: None), fpp, curated


def test_winners_play_on_fpp_10(fpp10):
    """Sending the running position here, as 9.3 needs, plays another song."""
    follower, fpp, store = fpp10
    saved = _keys(fpp.playlists[PLAYLIST])
    for want in (saved[39], saved[25], saved[10], saved[50]):
        _vote_and_hand_over(follower, fpp, store, want)
        assert slugify(fpp.get_status().sequence_name) == want, want
    assert getattr(fpp, "fresh_calls", 0) == 0


def test_fpp_10_jump_does_not_need_the_running_list(fpp10):
    follower, fpp, store = fpp10
    fpp.get_running_playlist = lambda: None
    want = _keys(fpp.playlists[PLAYLIST])[30]
    _vote_and_hand_over(follower, fpp, store, want)
    assert slugify(fpp.get_status().sequence_name) == want


@pytest.mark.parametrize("version,expected", [
    ("9.3", False), ("9.5", False), ("10.2", False), ("10.3", True),
    ("10.6", True), ("10.6.1", True), ("v10.10", True), ("11.0", True),
    ("11", True), ("unknown", False), ("", False)])
def test_which_fpp_counts_saved_rows(version, expected):
    from fppvote.fpp import jumps_by_saved_row
    assert jumps_by_saved_row(version) is expected
