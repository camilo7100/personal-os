import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
BOG = timezone(timedelta(hours=-5))


@pytest.fixture()
def db_(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DB", str(tmp_path / "pos.db"))
    monkeypatch.setenv("POS_HOME", str(tmp_path))
    for m in [m for m in sys.modules if m == "pos" or m.startswith("pos.")]:
        del sys.modules[m]
    from pos import db
    db.init_db()
    return db


ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:simple123@google.com
DTSTART:20270105T140000Z
DTEND:20270105T150000Z
SUMMARY:Reuni\\, con texto
DESCRIPTION:Línea uno\\nlínea dos que sigue
  y continúa
STATUS:CONFIRMED
END:VEVENT
BEGIN:VEVENT
UID:weekly@google.com
DTSTART;TZID=America/Bogota:20270104T190000
DTEND;TZID=America/Bogota:20270104T200000
RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=6
EXDATE;TZID=America/Bogota:20270106T190000
SUMMARY:Clase
END:VEVENT
BEGIN:VEVENT
UID:weekly@google.com
RECURRENCE-ID;TZID=America/Bogota:20270111T190000
DTSTART;TZID=America/Bogota:20270111T210000
DTEND;TZID=America/Bogota:20270111T220000
SUMMARY:Clase (movida)
END:VEVENT
BEGIN:VEVENT
UID:mothers@google.com
DTSTART;VALUE=DATE:20260510
DTEND;VALUE=DATE:20260511
RRULE:FREQ=YEARLY;BYMONTH=5;BYDAY=2SU
SUMMARY:Día de la Madre
END:VEVENT
BEGIN:VEVENT
UID:monthly@google.com
DTSTART;VALUE=DATE:20260131
RRULE:FREQ=MONTHLY;BYMONTHDAY=-1;UNTIL=20270430
SUMMARY:Fin de mes
END:VEVENT
END:VCALENDAR
"""


def test_parse_and_expand(db_):
    from pos import ical
    evs = ical.expand(ical.parse(ICS), date(2027, 1, 1), date(2027, 6, 30))
    by = lambda s: [e for e in evs if e["summary"].startswith(s)]  # noqa: E731
    simple = by("Reuni")[0]
    assert simple["id"] == "simple123" and simple["summary"] == "Reuni, con texto"
    assert simple["description"] == "Línea uno\nlínea dos que sigue y continúa"
    assert simple["start"] == {"dateTime": "2027-01-05T14:00:00+00:00"}
    clases = by("Clase")
    # 6 ocurrencias (lun/mié desde el 4 de enero) menos la del 6 (EXDATE); la del 11 se movió a las 21:00
    assert [c["start"]["dateTime"][:16] for c in clases] == ["2027-01-04T19:00", "2027-01-11T21:00", "2027-01-13T19:00", "2027-01-18T19:00", "2027-01-20T19:00"]
    assert clases[1]["summary"] == "Clase (movida)" and clases[1]["id"] == "weekly_20270112T000000Z"
    assert by("Día de la Madre")[0]["start"] == {"date": "2027-05-09"}  # segundo domingo de mayo de 2027
    assert [e["start"]["date"] for e in by("Fin de mes")] == ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"]


def test_pull_ical_moves_blocks_caches_and_proposes_coursera(db_, monkeypatch):
    from pos import calendar_sync as cal
    today = date.today()
    block_day = (today + timedelta(days=2)).isoformat()
    due = datetime.combine(today + timedelta(days=5), datetime.min.time(), BOG).replace(hour=23, minute=59)
    with db_.session() as con:
        tid = con.execute("INSERT INTO tasks(title) VALUES ('Estudiar estadística')").lastrowid
        con.execute("INSERT INTO calendar_sync(key, event_id, title, date) VALUES (?,?,?,?)", (f"block:{tid}:{block_day}:08:00", "blk1", "⏱ Estudiar", block_day))
        cal.ical_add(con, "primary", "https://calendar.google.com/calendar/ical/x/private-secreto/basic.ics")
        cal.ical_add(con, "coursera", "https://calendar.google.com/calendar/ical/y/private-otro/basic.ics")
        with pytest.raises(ValueError):
            cal.ical_add(con, "malo", "http://inseguro")
    moved = datetime.combine(today + timedelta(days=3), datetime.min.time(), BOG).replace(hour=10)
    feeds = {
        "https://calendar.google.com/calendar/ical/x/private-secreto/basic.ics": [
            {"id": "blk1", "summary": "⏱ Estudiar", "status": "confirmed",
             "start": {"dateTime": moved.isoformat()}, "end": {"dateTime": (moved + timedelta(minutes=90)).isoformat()}},
            {"id": "otro", "summary": "Almuerzo", "start": {"dateTime": moved.isoformat()}, "end": {"dateTime": moved.isoformat()}}],
        "https://calendar.google.com/calendar/ical/y/private-otro/basic.ics": [
            {"id": "crs1", "summary": "Assignment Due -- Estadística", "description": "- Taller 3<br>https://coursera.org/x",
             "start": {"dateTime": (due - timedelta(hours=1)).isoformat()}, "end": {"dateTime": due.isoformat()}}],
    }
    msg = cal.pull_ical(today, reader=lambda url, a, b: feeds[url])
    assert "bloques: 1 movidos" in msg and "coursera: 1 cambio(s) propuestos" in msg and "secreto" not in msg
    with db_.session() as con:
        t = con.execute("SELECT scheduled_date, start_time FROM tasks WHERE id=?", (tid,)).fetchone()
        assert (t["scheduled_date"], t["start_time"]) == ((today + timedelta(days=3)).isoformat(), "10:00")
        assert con.execute("SELECT COUNT(*) FROM gcal_events WHERE calendar='primary'").fetchone()[0] == 2
        assert con.execute("SELECT 1 FROM meta WHERE key='coursera:proposal'").fetchone()  # propone, no aplica
        assert not con.execute("SELECT 1 FROM tasks WHERE source='coursera'").fetchone()
    # la siguiente hora no vuelve a proponer (hay una propuesta esperando tu respuesta)
    assert "propuestos" not in cal.pull_ical(today, reader=lambda url, a, b: feeds[url])


def test_empty_primary_never_wipes_blocks_and_errors_hide_the_url(db_):
    from pos import calendar_sync as cal
    today = date.today()
    day = (today + timedelta(days=1)).isoformat()
    with db_.session() as con:
        tid = con.execute("INSERT INTO tasks(title, scheduled_date, start_time) VALUES ('Bloque', ?, '08:00')", (day,)).lastrowid
        con.execute("INSERT INTO calendar_sync(key, event_id, title, date) VALUES (?,?,?,?)", (f"block:{tid}:{day}:08:00", "b", "⏱", day))
        cal.ical_add(con, "primary", "https://example.com/private-secreto.ics")
    msg = cal.pull_ical(today, reader=lambda url, a, b: [])
    assert "llegó vacío" in msg
    with db_.session() as con:
        assert con.execute("SELECT 1 FROM calendar_sync WHERE key LIKE 'block:%'").fetchone()

    def boom(url, a, b):
        raise OSError(f"no conecta a {url}")
    with pytest.raises(RuntimeError) as e:
        cal.pull_ical(today, reader=boom)
    assert "secreto" not in str(e.value)


def test_job_is_registered(db_):
    from pos import jobs
    assert "calendar-pull" in jobs.REGISTRY
    assert "sin calendarios" in jobs.REGISTRY["calendar-pull"]()
