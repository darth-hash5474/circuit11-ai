"""Daily database copies."""
import sqlite3

from shelf.accounts import Store
from shelf.backup import backup_now


def test_backup_copies_data_and_keeps_only_recent(tmp_path):
    store = Store(tmp_path / "shelf.db")
    uid = store.create_user("owner@example.com", "correct horse 42")
    store.create_assistant(uid, {})
    day = 86400
    paths = [backup_now(store.path, tmp_path / "backups", keep=3, now=1_800_000_000 + i * day) for i in range(5)]
    left = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert left == [p.name for p in paths[-3:]]                  # only the newest 3 days kept
    with sqlite3.connect(paths[-1]) as c:                        # the copy is a working database
        assert c.execute("SELECT COUNT(*) FROM assistants").fetchone()[0] == 1
    assert not list((tmp_path / "backups").glob("*.partial"))


def test_same_day_backup_is_replaced(tmp_path):
    store = Store(tmp_path / "shelf.db")
    a = backup_now(store.path, tmp_path / "b", now=1_800_000_000)
    b = backup_now(store.path, tmp_path / "b", now=1_800_000_000 + 60)
    assert a == b and len(list((tmp_path / "b").iterdir())) == 1
