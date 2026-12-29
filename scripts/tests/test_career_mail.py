import sys
from datetime import date, timedelta
from email.message import EmailMessage
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def db_(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DB", str(tmp_path / "pos.db"))
    monkeypatch.setenv("POS_HOME", str(tmp_path))
    for m in [m for m in sys.modules if m == "pos" or m.startswith("pos.")]:
        del sys.modules[m]
    from pos import db
    db.init_db()
    return db


@pytest.mark.parametrize("subject, body, expected", [
    ("Camilo, your application was sent to Rappi", "", "applied"),
    ("Camilo, tu solicitud se envió a Bancolombia", "", "applied"),
    ("Thank you for applying to Globant!", "We will review your profile.", "applied"),
    ("Gracias por postularte", "Hemos recibido tu postulación para el cargo de Analista de Datos Senior.", "applied"),
    ("Invitación a entrevista - Científico de Datos", "Queremos agendar una llamada contigo.", "interview"),
    ("Update on your application", "Unfortunately, we have decided to move forward with other candidates.", "rejected"),
    ("Resultado del proceso", "Lamentablemente no fuiste seleccionado en esta ocasión.", "rejected"),
    ("15 empleos que te pueden interesar", "Data Scientist en Bogotá", None),
    ("Tu factura de diciembre", "Valor a pagar", None),
])
def test_detect(db_, subject, body, expected):
    from pos import career
    assert career.detect(subject, body) == expected


def test_guess_company_and_role(db_):
    from pos import career
    assert career.guess_company("Camilo, your application was sent to Rappi", "", "LinkedIn", "jobs-noreply@linkedin.com") == "Rappi"
    assert career.guess_company("Thank you for applying to Globant!", "", "Globant Careers", "no-reply@greenhouse.io") == "Globant"
    assert career.guess_company("Gracias por postularte", "", "Talento Humano Grupo Éxito", "seleccion@grupo-exito.com") == "Grupo Éxito"
    assert career.guess_company("Hemos recibido tu hoja de vida", "", "", "no-reply@computrabajo.com") is None
    assert career.guess_role("Gracias", "Hemos recibido tu postulación para el cargo de Analista de Datos Senior. Pronto") == "Analista de Datos Senior"


def test_from_email_lifecycle(db_):
    from pos import career, reminders
    today = date.today().isoformat()
    with db_.session() as con:
        r = career.from_email(con, 1, "Camilo, your application was sent to Rappi", "for the Data Scientist role", "LinkedIn", "jobs-noreply@linkedin.com", today)
        assert r["event"] == "applied" and r["company"] == "Rappi"
        a = con.execute("SELECT * FROM applications WHERE id=?", (r["application_id"],)).fetchone()
        assert a["status"] == "applied" and a["applied_on"] == today
        assert a["next_step_date"] == (date.today() + timedelta(days=10)).isoformat()
        # el mismo aviso dos veces no duplica la postulación
        again = career.from_email(con, 2, "Camilo, your application was sent to Rappi", "", "LinkedIn", "jobs-noreply@linkedin.com", today)
        assert again["event"] == "duplicate" and con.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
        # entrevista: avanza el estado y deja un siguiente paso para hoy (el motor de alertas lo avisa)
        career.from_email(con, 3, "Entrevista con Rappi", "Queremos agendar una llamada.", "Rappi Talent", "talent@rappi.com", today)
        a = con.execute("SELECT * FROM applications WHERE id=?", (r["application_id"],)).fetchone()
        assert a["status"] == "interview" and a["next_step_date"] == today
        keys = [k for k, *_ in reminders.evaluate(con)]
        assert f"app:{a['id']}:{today}" in keys
        # una confirmación tardía no devuelve la postulación a «applied»
        career.from_email(con, 4, "Thank you for applying to Rappi", "", "Rappi", "no-reply@rappi.com", today)
        assert con.execute("SELECT status FROM applications WHERE id=?", (a["id"],)).fetchone()[0] == "interview"
        # rechazo: cierra y quita el seguimiento
        career.from_email(con, 5, "Update on your application", "Unfortunately we will not be moving forward. Rappi", "Rappi Talent", "talent@rappi.com", today)
        a = con.execute("SELECT * FROM applications WHERE id=?", (a["id"],)).fetchone()
        assert a["status"] == "rejected" and a["next_step_date"] is None
        s = career.week_summary(con, today)
        assert s["applied_7d"] == 1 and s["rejected_7d"] == 1 and s["interviews_7d"] == 1


def test_offer_is_not_closed_by_generic_rejection(db_):
    from pos import career
    with db_.session() as con:
        app_id = career.add_application(con, "Globant", "Data Engineer", status="offer")
        r = career.from_email(con, 9, "Proceso de selección", "Lamentablemente la vacante de Globant se cerró", "Globant", "rh@globant.com")
        assert r["event"] == "ignored"
        assert con.execute("SELECT status FROM applications WHERE id=?", (app_id,)).fetchone()[0] == "offer"


def test_mail_ingest_hooks_portal_confirmations(db_):
    from pos import mail
    msg = EmailMessage()
    msg["From"] = "LinkedIn <jobs-noreply@linkedin.com>"
    msg["Subject"] = "Camilo, your application was sent to Mercado Libre"
    msg["Message-ID"] = "<abc@linkedin.com>"
    msg["Date"] = "Mon, 28 Dec 2026 10:00:00 -0500"
    msg["List-Unsubscribe"] = "<https://linkedin.com/unsub>"
    msg.set_content("Your application for Senior Data Analyst was sent to Mercado Libre.")
    with db_.session() as con:
        assert mail.store_message(con, "personal", "INBOX", msg, {})
        e = con.execute("SELECT category, needs_claude FROM emails").fetchone()
        assert e["category"] == "career" and e["needs_claude"] == 0
        a = con.execute("SELECT a.status, c.name FROM applications a JOIN companies c ON c.id=a.company_id").fetchone()
        assert a["status"] == "applied" and a["name"] == "Mercado Libre"


def test_weekly_review_has_career_and_study(db_):
    from pos import briefing, career, plans, tgfmt
    today = date.today().isoformat()
    with db_.session() as con:
        career.from_email(con, 1, "Camilo, your application was sent to Rappi", "", "LinkedIn", "jobs-noreply@linkedin.com", today)
        pid = plans.create_plan(con, "Curso de estadística", "# Módulo 1\n- Lección 1 (30 min)\n- Lección 2 (30 min)\n", start=today)
        item = con.execute("SELECT id FROM plan_items WHERE plan_id=? ORDER BY id LIMIT 1", (pid,)).fetchone()["id"]
        plans.toggle_item(con, item)
        con.execute("INSERT INTO tasks(title, due_date, tags) VALUES ('📚 Estadística: Taller 3', ?, 'maestria,coursera')",
                    ((date.today() + timedelta(days=3)).isoformat(),))
        g = briefing.gather(con)
    text = briefing.render("weekly", g)
    assert "### Carrera" in text and "postulaciones enviadas: **1**" in text
    assert "### Estudio" in text and "Curso de estadística" in text and "Taller 3" in text
    tg = tgfmt.weekly(g)
    assert "💼 Empleo: 1 postulaciones" in tg and "📚 Estudio:" in tg


def test_weekly_review_stays_quiet_without_data(db_):
    from pos import briefing
    with db_.session() as con:
        text = briefing.render("weekly", briefing.gather(con))
    assert "### Carrera" not in text and "### Estudio" not in text


def test_from_mail_cli_is_dry_run_unless_apply(db_):
    from typer.testing import CliRunner
    from pos.cli import app
    now = date.today().isoformat()
    with db_.session() as con:
        con.execute("INSERT INTO emails(account, message_id, date, from_addr, from_name, subject, body_text) VALUES (?,?,?,?,?,?,?)",
                    ("personal", "<m1>", now, "jobs-noreply@linkedin.com", "LinkedIn", "Camilo, your application was sent to Rappi", ""))
    r = CliRunner()
    out = r.invoke(app, ["career", "from-mail", "--days", "30"]).stdout
    assert "PRUEBA EN SECO" in out and "Rappi" in out
    with db_.session() as con:
        assert con.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0
        assert con.execute("SELECT category FROM emails").fetchone()[0] != "career"
        assert not con.execute("SELECT 1 FROM audit_log WHERE action='career.mail'").fetchone()
    out = r.invoke(app, ["career", "from-mail", "--days", "30", "--apply"]).stdout
    assert "guardados" in out
    with db_.session() as con:
        assert con.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
