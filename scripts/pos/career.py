"""Empleo y carrera: seguimiento de vacantes y postulaciones. Nunca postula por su cuenta (SENSITIVE_ACTION)."""
import re
import unicodedata
from datetime import date, datetime, timedelta

import typer

from . import db
from .util import JSON, emit

app = typer.Typer(help="Carrera y empleo", no_args_is_help=True)
STATUSES = ("saved", "applied", "interview", "offer", "rejected", "withdrawn")


def add_application(con, company: str, role: str, url: str = "", status: str = "saved", next_step: str = "",
                    next_step_date: str | None = None, notes: str = "") -> int:
    if status not in STATUSES:
        raise ValueError(f"status: {', '.join(STATUSES)}")
    con.execute("INSERT OR IGNORE INTO companies(name) VALUES (?)", (company.strip(),))
    cid = con.execute("SELECT id FROM companies WHERE name=?", (company.strip(),)).fetchone()["id"]
    cur = con.execute(
        "INSERT INTO applications(company_id, role, status, url, next_step, next_step_date, notes) VALUES (?,?,?,?,?,?,?)",
        (cid, role.strip(), status, url, next_step, next_step_date or None, notes))
    db.audit(con, "career.add", "WRITE", f"application:{cur.lastrowid}", detail=f"{company} — {role}")
    return cur.lastrowid


def update_application(con, app_id: int, **fields) -> None:
    fields = {k: (v or None) if k == "next_step_date" else v for k, v in fields.items() if v is not None}
    if fields.get("status") and fields["status"] not in STATUSES:
        raise ValueError(f"status: {', '.join(STATUSES)}")
    if not fields:
        raise ValueError("nada que actualizar")
    if fields.get("status") == "applied":
        con.execute("UPDATE applications SET applied_on=COALESCE(applied_on, date('now')) WHERE id=?", (app_id,))
    con.execute(f"UPDATE applications SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), app_id))
    db.audit(con, "career.update", "WRITE", f"application:{app_id}", detail=str(fields)[:200])


@app.command("add")
def add(company: str, role: str, url: str = "", status: str = "saved", next_step: str = "",
        next_step_date: str = typer.Option(None, help="YYYY-MM-DD"), notes: str = "") -> None:
    """Registra una vacante/postulación (la empresa se crea si no existe)."""
    try:
        with db.session() as con:
            typer.echo(f"application #{add_application(con, company, role, url, status, next_step, next_step_date, notes)}")
    except ValueError as e:
        raise typer.BadParameter(str(e))


@app.command("update")
def update(app_id: int, status: str = typer.Option(None), next_step: str = typer.Option(None),
           next_step_date: str = typer.Option(None), notes: str = typer.Option(None)) -> None:
    try:
        with db.session() as con:
            update_application(con, app_id, status=status, next_step=next_step, next_step_date=next_step_date, notes=notes)
    except ValueError as e:
        raise typer.BadParameter(str(e))
    typer.echo("ok")


def board(con) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT a.id, c.name AS company, a.role, a.status, a.applied_on, a.next_step, a.next_step_date, a.url "
        "FROM applications a JOIN companies c ON c.id=a.company_id WHERE a.status NOT IN ('rejected','withdrawn') "
        "ORDER BY CASE a.status WHEN 'offer' THEN 0 WHEN 'interview' THEN 1 WHEN 'applied' THEN 2 ELSE 3 END, COALESCE(a.next_step_date,'9999')")]


@app.command("board")
def board_cmd(as_json: bool = JSON) -> None:
    with db.session() as con:
        emit(board(con), as_json, ["id", "status", "company", "role", "next_step_date", "next_step"])


# ---------- Correo → tablero: las confirmaciones de los portales actualizan las postulaciones solas ----------
# Determinista: patrones en asunto y cuerpo. Nunca responde ni postula; solo registra lo que ya pasó y agenda el seguimiento.

RE_REJECTED = re.compile(
    r"lamentablemente|desafortunadamente|no (continuar[aá]s?|seguir[aá]s?|avanzar[aá]s?) (en|con) el proceso|no fuiste seleccionad|"
    r"no has sido seleccionad|otros? candidat|otro perfil|unfortunately|regret to inform|not (to )?(move|moving) forward|"
    r"decided to (pursue|move forward with) other|will not be (moving|proceeding)|position has been filled|no longer (being )?considered", re.I)
RE_INTERVIEW = re.compile(
    r"entrevista|interview|agendar (una )?(llamada|reuni[oó]n)|schedule a (call|chat|time)|next steps? in (the|our) (hiring|recruiting)|"
    r"pr[oó]xim[oa]s? (etapa|paso)s? del proceso|prueba t[eé]cnica|technical (test|assessment)|assessment|caso pr[aá]ctico", re.I)
RE_APPLIED = re.compile(
    r"your application was sent to|tu (solicitud|postulaci[oó]n) (se envi[oó]|fue enviada) a|thank(s| you) for (applying|your application)|"
    r"gracias por (postularte|aplicar|tu postulaci[oó]n|tu inter[eé]s)|(hemos|ya) recibi(do)? tu (postulaci[oó]n|solicitud|hoja de vida|aplicaci[oó]n)|"
    r"application (has been )?received|we('ve| have) received your application|postulaci[oó]n (exitosa|recibida|enviada)|aplicaste a|you applied (to|for)", re.I)
RE_IGNORE = re.compile(r"empleos? (que te pueden interesar|recomendad)|jobs? (you may be interested|recommended|alert)|nuevas? vacantes? para ti|"
                       r"\d+ (new )?jobs? (for|in)|alerta de empleo|job alert", re.I)
COMPANY_AFTER = re.compile(
    r"(?:application was sent to|se envi[oó] a|fue enviada a|for applying (?:to|at)|for your application (?:to|at)|for your interest in|"
    r"postularte (?:a|en)|aplicar (?:a|en)|tu inter[eé]s en|aplicaste a|you applied to|applying for .{3,80}? at)\s+"
    r"(?P<c>[A-ZÁÉÍÓÚÑ0-9][\w&.,'´\- ]{1,60}?)(?=[!.,:;\n]| - | — | \||$| for | para | por | y | and )", re.I)
ROLE_PATTERNS = re.compile(
    r"(?:para el cargo de|para la vacante (?:de )?|al cargo de|a la vacante (?:de )?|for the (?:role|position) of|for the|applying for|"
    r"application for(?: the)?|postulaci[oó]n (?:a|para)(?: el cargo| la vacante| el puesto)?(?: de)?)\s+[«\"“']?(?P<r>[A-ZÁÉÍÓÚÑ][\w/&+#().,\- ]{2,70}?)[»\"”']?"
    r"(?=\s+(?:role|position|at|en|in|con|with)\b|[.,:;!\n]| - | — |$)", re.I)
SENDER_NOISE = re.compile(r"\b(hiring team|recruiting( team)?|talent( acquisition)?( team)?|careers?|jobs|empleos|reclutamiento|selecci[oó]n|"
                          r"gesti[oó]n humana|recursos humanos|talento humano|via linkedin|on linkedin|no-?reply|notifications?)\b", re.I)
PLATFORM_SENDERS = re.compile(r"linkedin|indeed|computrabajo|elempleo|magneto|workday|myworkdayjobs|greenhouse|lever\.co|smartrecruiters|"
                              r"teamtailor|bamboohr|icims|successfactors|taleo|jobvite|recruitee|getonbrd|torre\.(co|ai)|hirint|ashby", re.I)
RANK = {"saved": 0, "applied": 1, "interview": 2, "offer": 3}


def follow_up_days() -> int:
    from . import reminders
    return int(reminders.cfg().get("application_followup_days", 10))


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(s\.?a\.?s?|s\.?a\.?|ltda|inc|llc|ltd|corp(oration)?|gmbh|sl|colombia|latam)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def detect(subject: str, body: str = "") -> str | None:
    """Qué dice el correo de una postulación: 'applied' | 'interview' | 'rejected' | None (no es de una postulación)."""
    text = f"{subject}\n{(body or '')[:3000]}"
    if RE_IGNORE.search(subject or ""):
        return None
    if RE_REJECTED.search(text):
        return "rejected"
    if RE_APPLIED.search(text):  # antes que entrevista: «gracias por postularte, si avanzas te llamaremos a entrevista» es solo una confirmación
        return "interview" if RE_INTERVIEW.search(subject or "") else "applied"
    if RE_INTERVIEW.search(subject or ""):
        return "interview"
    return None


def guess_company(subject: str, body: str, from_name: str, from_addr: str) -> str | None:
    for text in (subject or "", (body or "")[:1500]):
        m = COMPANY_AFTER.search(text)
        if m:
            c = re.sub(r"\s+", " ", m.group("c")).strip(" .,-'")
            if c and _norm(c) not in ("", "nosotros", "us", "our company", "la empresa", "nuestra empresa", "la compania"):
                return c[:80]
    name = SENDER_NOISE.sub(" ", from_name or "")
    name = re.sub(r"[\s|·\-]+", " ", name).strip(" .,-")
    if name and not PLATFORM_SENDERS.search(name) and not PLATFORM_SENDERS.search(from_addr or ""):
        return name[:80]
    domain = (from_addr or "").rsplit("@", 1)[-1].split(".")
    if len(domain) >= 2 and not PLATFORM_SENDERS.search(from_addr or ""):
        core = domain[-3] if len(domain) >= 3 and domain[-2] in ("com", "co", "net", "org") else domain[-2]
        return core.capitalize()
    return None


def guess_role(subject: str, body: str) -> str | None:
    for text in (subject or "", (body or "")[:1500]):
        m = ROLE_PATTERNS.search(text)
        if m:
            r = re.sub(r"\s+", " ", m.group("r")).strip(" .,-")
            if 2 < len(r) <= 70 and _norm(r) not in ("position", "role", "job", "vacante", "cargo"):
                return r
    return None


def _find(con, company: str, role: str | None):
    key = _norm(company)
    rows = [r for r in con.execute(
        "SELECT a.id, a.role, a.status, a.applied_on, c.name AS company FROM applications a JOIN companies c ON c.id=a.company_id "
        "ORDER BY CASE WHEN a.status IN ('rejected','withdrawn') THEN 1 ELSE 0 END, a.id DESC")
        if _norm(r["company"]) == key or (key and (key in _norm(r["company"]).split() or _norm(r["company"]) in key.split()))]
    if role:
        same = [r for r in rows if _norm(r["role"]) == _norm(role)]
        if same:
            return same[0]
    open_ = [r for r in rows if r["status"] not in ("rejected", "withdrawn")]
    return open_[0] if open_ else None


def from_email(con, email_id: int | None, subject: str, body: str, from_name: str, from_addr: str, received: str | None = None) -> dict | None:
    """Aplica al tablero lo que dice un correo de postulación. Devuelve {'application_id', 'event', 'company', 'role'} o None.
    No retrocede estados (una confirmación tardía no deshace una entrevista) y una oferta no la cierra un correo de rechazo genérico."""
    event = detect(subject, body)
    if not event:
        return None
    company = guess_company(subject, body, from_name, from_addr)
    if not company:
        return None
    role = guess_role(subject, body)
    day = (received or datetime.now().isoformat())[:10]
    ref = f"correo #{email_id}" if email_id else "correo"
    row = _find(con, company, role)
    if row is None:
        status = event
        fu = (date.fromisoformat(day) + timedelta(days=follow_up_days())).isoformat() if event == "applied" else day
        step = "Hacer seguimiento si no han respondido" if event == "applied" else "Responder y agendar la entrevista" if event == "interview" else ""
        con.execute("INSERT OR IGNORE INTO companies(name) VALUES (?)", (company,))
        cid = con.execute("SELECT id FROM companies WHERE name=?", (company,)).fetchone()["id"]
        app_id = con.execute(
            "INSERT INTO applications(company_id, role, status, applied_on, next_step, next_step_date, notes) VALUES (?,?,?,?,?,?,?)",
            (cid, role or "(cargo por confirmar)", status, day if event != "rejected" else None, step or None,
             fu if step else None, f"Creada desde {ref} ({day})")).lastrowid
    else:
        app_id = row["id"]
        cur_status = row["status"]
        if event == "rejected":
            if cur_status == "offer":
                return {"application_id": app_id, "event": "ignored", "company": company, "role": role}
            con.execute("UPDATE applications SET status='rejected', next_step=NULL, next_step_date=NULL WHERE id=?", (app_id,))
        elif cur_status in ("rejected", "withdrawn") or RANK.get(event, 0) <= RANK.get(cur_status, 0):
            if event == "applied" and cur_status == "applied":
                return {"application_id": app_id, "event": "duplicate", "company": company, "role": role}
            if cur_status in ("rejected", "withdrawn"):
                return {"application_id": app_id, "event": "ignored", "company": company, "role": role}
            # ya estaba en un estado igual o más avanzado: solo queda la nota
        elif event == "applied":
            fu = (date.fromisoformat(day) + timedelta(days=follow_up_days())).isoformat()
            con.execute("UPDATE applications SET status='applied', applied_on=COALESCE(applied_on, ?), next_step=?, next_step_date=? WHERE id=?",
                        (day, "Hacer seguimiento si no han respondido", fu, app_id))
        elif event == "interview":
            con.execute("UPDATE applications SET status='interview', next_step=?, next_step_date=? WHERE id=?",
                        ("Responder y agendar la entrevista", day, app_id))
        if role and row["role"] == "(cargo por confirmar)":
            con.execute("UPDATE applications SET role=? WHERE id=?", (role, app_id))
        con.execute("UPDATE applications SET notes=TRIM(COALESCE(notes,'') || char(10) || ?) WHERE id=?",
                    (f"{day}: {event} ({ref})", app_id))
    db.audit(con, "career.mail", "WRITE", f"application:{app_id}", detail=f"{event} · {company} · {role or ''} · {ref}", actor="job")
    return {"application_id": app_id, "event": event, "company": company, "role": role}


def week_summary(con, today: str | None = None) -> dict:
    """Lo de la semana en empleo: postulaciones enviadas, entrevistas, rechazos y seguimientos pendientes."""
    today = today or date.today().isoformat()
    since = (date.fromisoformat(today) - timedelta(days=7)).isoformat()
    ev = lambda kind: con.execute("SELECT COUNT(DISTINCT target) FROM audit_log WHERE action IN ('career.mail','career.update','career.add') "
                                  "AND date(ts) > date(?) AND detail LIKE ?", (since, f"%{kind}%")).fetchone()[0]
    applied = con.execute("SELECT COUNT(*) FROM applications WHERE applied_on > ? AND applied_on <= ?", (since, today)).fetchone()[0]
    follow = [dict(r) for r in con.execute(
        "SELECT a.id, c.name AS company, a.role, a.next_step_date FROM applications a JOIN companies c ON c.id=a.company_id "
        "WHERE a.status='applied' AND a.next_step_date IS NOT NULL AND a.next_step_date <= ? ORDER BY a.next_step_date",
        ((date.fromisoformat(today) + timedelta(days=7)).isoformat(),))]
    active = con.execute("SELECT COUNT(*) FROM applications WHERE status IN ('applied','interview','offer')").fetchone()[0]
    interviews = [dict(r) for r in con.execute(
        "SELECT c.name AS company, a.role FROM applications a JOIN companies c ON c.id=a.company_id WHERE a.status='interview' ORDER BY a.id DESC")]
    return {"applied_7d": applied, "interviews_7d": ev("interview"), "rejected_7d": ev("rejected"), "active": active,
            "interviews_open": interviews, "follow_ups": follow}


@app.command("from-mail")
def from_mail_cmd(days: int = typer.Option(60, help="Revisa los correos ya guardados de los últimos N días"),
                  apply: bool = typer.Option(False, "--apply", help="Escribe en el tablero. Sin esta opción solo muestra lo que haría.")) -> None:
    """Pasa por el tablero los correos ya guardados (útil la primera vez; después lo hace solo el job mail-ingest).
    Por defecto es una prueba en seco: muestra los cambios y no guarda nada. Con --apply los guarda."""
    n = 0
    con = db.connect()
    try:
        rows = con.execute("SELECT id, date, from_addr, from_name, subject, body_text FROM emails WHERE date >= date('now', ?) ORDER BY date",
                           (f"-{days} day",)).fetchall()
        for r in rows:
            res = from_email(con, r["id"], r["subject"] or "", r["body_text"] or "", r["from_name"] or "", r["from_addr"] or "", r["date"])
            if res and res["event"] not in ("duplicate", "ignored"):
                con.execute("UPDATE emails SET category='career' WHERE id=?", (r["id"],))
                n += 1
                typer.echo(f"{res['event']:<9} {res['company']} — {res['role'] or '(cargo por confirmar)'}  (correo #{r['id']}, {(r['date'] or '')[:10]})")
        if apply:
            con.commit()
        else:
            con.rollback()
    finally:
        con.close()
    if apply:
        typer.echo(f"{n} cambio(s) guardados en el tablero desde {len(rows)} correos")
    else:
        typer.echo(f"PRUEBA EN SECO: {n} cambio(s) posibles desde {len(rows)} correos; no se guardó nada. Para guardarlos: pos career from-mail --days {days} --apply")
