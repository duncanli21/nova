"""A timer survives a restart: the timer file in the plugin's data folder is written on every
change, reloaded at server start, and a timer that came due while Nova was down is said once.
Offline: the clock is faked and the phone push is faked."""

import asyncio
import json

BASE = 1_800_000_000.0  # a fixed wall-clock second: nothing here reads the host's clock


def restart(T, wall, mono):
    """What a restart leaves: the module's state gone, then the server_start load."""
    for task in list(T.app.spawned):
        task.cancel()
    T.t._timers.clear()
    T.t._missed.clear()
    T.t._wall_now = lambda: wall
    T.t._mono_now = lambda: mono
    T.t.load(T.app)


def test_a_timer_is_saved_when_it_is_set(timers, tmp_path):
    T = timers(data_dir=tmp_path)
    T.t._wall_now = lambda: BASE
    T.t._mono_now = lambda: 1000.0

    async def go():
        T.AT.set_timer(minutes=10, label="pasta timer")

    asyncio.run(go())
    (row,) = json.loads((tmp_path / "timers.json").read_text())
    assert list(row) == ["id", "label", "due", "created", "seconds"]
    assert row["label"] == "pasta" and row["seconds"] == 600
    assert row["due"] == BASE + 600 and row["created"] == BASE
    assert row["id"] == 1


def test_cancelling_a_timer_removes_it_from_the_file(timers, tmp_path):
    T = timers(data_dir=tmp_path)
    T.t._wall_now = lambda: BASE
    T.t._mono_now = lambda: 1000.0

    async def go():
        T.AT.set_timer(minutes=10, label="pasta")
        T.AT.set_timer(minutes=5, label="tea")
        assert [r["label"] for r in json.loads((tmp_path / "timers.json").read_text())] == [
            "pasta",
            "tea",
        ]
        assert T.AT.cancel_timer("pasta")["cancelled"] == ["pasta"]

    asyncio.run(go())
    assert [r["label"] for r in json.loads((tmp_path / "timers.json").read_text())] == ["tea"]


def test_a_restart_rearms_the_time_that_was_left(timers, tmp_path):
    T = timers(data_dir=tmp_path)
    T.t._wall_now = lambda: BASE
    T.t._mono_now = lambda: 1000.0

    async def go():
        T.AT.set_timer(minutes=10, label="pasta")
        restart(T, wall=BASE + 120, mono=5000.0)
        return T.t.list_timers()["timers"]

    running = asyncio.run(go())
    assert [t["label"] for t in running] == ["pasta"]
    assert running[0]["remaining_s"] == 480
    (tid, t) = next(iter(T.t._timers.items()))
    assert t["due"] == 5000.0 + 480 and t["handle"] is not None
    assert list(json.loads((tmp_path / "timers.json").read_text())[0]) == [
        "id",
        "label",
        "due",
        "created",
        "seconds",
    ]


def test_a_timer_that_came_due_while_down_is_announced_once(timers, tmp_path):
    T = timers(data_dir=tmp_path)
    T.t._wall_now = lambda: BASE
    T.t._mono_now = lambda: 1000.0
    T.app.say_later_result = 1

    async def go():
        T.AT.set_timer(minutes=5, label="pasta")
        restart(T, wall=BASE + 600, mono=5000.0)
        assert T.t.list_timers()["timers"] == []  # it is not running any more
        assert T.app.said == []  # and it waits for the first session
        await T.t.announce_missed(T.app)
        await T.t.announce_missed(T.app)  # a second session hears nothing more

    asyncio.run(go())
    ((kind, result),) = T.app.said
    assert kind == "timer"
    assert list(result) == ["timer", "done", "duration", "say"]
    assert result == {
        "timer": "pasta",
        "done": True,
        "duration": "5 minutes",
        "say": "Your pasta timer went off while I was restarting",
    }
    assert json.loads((tmp_path / "timers.json").read_text()) == []


def test_an_unreadable_file_is_kept_as_bad_and_the_plugin_starts_empty(timers, tmp_path, caplog):
    (tmp_path / "timers.json").write_text("{not json")
    T = timers(data_dir=tmp_path)

    T.t.load(T.app)

    assert T.t.list_timers()["timers"] == []
    assert not (tmp_path / "timers.json").exists()
    (bad,) = list(tmp_path.glob("timers.json.bad*"))
    assert bad.read_text() == "{not json"
    assert [r.levelname for r in caplog.records].count("WARNING") == 1


def test_a_valid_file_holding_an_entry_it_cannot_read_is_bad_too(timers, tmp_path):
    (tmp_path / "timers.json").write_text(json.dumps([{"id": 1, "label": "pasta"}]))
    T = timers(data_dir=tmp_path)
    T.t.load(T.app)
    assert T.t.list_timers()["timers"] == []
    assert len(list(tmp_path.glob("timers.json.bad*"))) == 1
