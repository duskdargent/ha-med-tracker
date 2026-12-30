import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import logic as L
from app.db import db, init_db

JPEG = b"\xff\xd8\xff\xe0" + b"pill" * 50
JPEG2 = b"\xff\xd8\xff\xe0" + b"other" * 50


@pytest.fixture()
def cl(tmp_path, monkeypatch):
    monkeypatch.setenv("MED_DB", str(tmp_path / "p.db"))
    for k in ("API_KEY", "APP_PASSWORD", "SUPERVISOR_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    from app.main import app
    with TestClient(app) as client:
        yield client


def add(cl, name="A"):
    return cl.post("/api/meds", json={"name": name, "initial_stock": 30,
                                      "slots": [{"qty": 1, "time": "08:00"}]}).json()


def test_photo_add_show_replace_remove(cl):
    m = add(cl)
    url = f"/api/meds/{m['id']}/photo"
    assert m["photo"] is None and cl.get(url).status_code == 404
    first = cl.put(url, content=JPEG).json()
    r = cl.get(url)
    assert r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    assert cl.get("/api/meds").json()[0]["photo"] == first
    assert cl.get("/api/today").json()["buckets"][0]["items"][0]["photo"] == first
    assert cl.put(url, content=JPEG2).json()["tag"] != first["tag"]
    assert cl.get(url).content == JPEG2
    assert cl.delete(url).json() == {"ok": True}
    assert cl.get("/api/meds").json()[0]["photo"] is None


def test_editing_and_refilling_keep_the_photo(cl):
    m = add(cl)
    p = cl.put(f"/api/meds/{m['id']}/photo", content=JPEG).json()
    assert cl.put(f"/api/meds/{m['id']}", json={"name": "B"}).json()["photo"] == p
    assert cl.post(f"/api/meds/{m['id']}/refill", json={"qty": 30}).json()["photo"] == p
    assert cl.put(f"/api/meds/{m['id']}", json={"track_stock": False}).json()["photo"] == p


def test_bad_photos_are_refused_and_the_old_one_stays(cl):
    m = add(cl)
    url = f"/api/meds/{m['id']}/photo"
    cl.put(url, content=JPEG)
    assert cl.put(url, content=b"<svg onload=alert(1)>").status_code == 409
    assert cl.put(url, content=b"").status_code == 409
    assert cl.put(url, content=JPEG + b"x" * L.PHOTO_MAX).status_code == 409
    assert cl.get(url).content == JPEG
    assert cl.put("/api/meds/999/photo", content=JPEG).status_code == 404


def test_deleting_a_med_deletes_its_photo(cl):
    m = add(cl)
    cl.put(f"/api/meds/{m['id']}/photo", content=JPEG)
    cl.delete(f"/api/meds/{m['id']}?hard=true")
    with db() as c:
        assert L.rows(c, "SELECT * FROM med_photos") == []


def test_photo_survives_backup_and_restore(cl):
    m = add(cl)
    url = f"/api/meds/{m['id']}/photo"
    cl.put(url, content=JPEG)
    backup = cl.get("/api/backup/download").content
    cl.put(url, content=JPEG2)
    assert cl.post("/api/backup/restore", content=backup).status_code == 200
    assert cl.get(url).content == JPEG


def test_older_database_and_older_backup_get_the_photo_table(cl, tmp_path):
    add(cl, "Old")
    old = tmp_path / "old.db"
    old.write_bytes(cl.get("/api/backup/download").content)
    con = sqlite3.connect(old)
    con.execute("DROP TABLE med_photos")
    con.commit()
    con.close()
    assert cl.post("/api/backup/restore", content=old.read_bytes()).status_code == 200
    assert cl.get("/api/meds").json()[0]["name"] == "Old"
    with db() as c:
        c.execute("DROP TABLE med_photos")
    init_db()
    assert cl.get("/api/meds").json()[0]["photo"] is None


def test_page_is_always_rechecked(cl):
    r = cl.get("/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
