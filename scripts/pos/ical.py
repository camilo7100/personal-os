"""Lector mínimo de calendarios iCalendar (.ics), sin dependencias: convierte la «dirección secreta en formato iCal» de Google
Calendar (u Outlook) en eventos con la misma forma que devuelve la API de Google ({id, summary, description, start, end, status}).
Así los jobs de Windows leen el calendario sin OAuth ni la app de Claude abierta. Solo lectura: nunca escribe en el calendario.

Recurrencias: DAILY/WEEKLY/MONTHLY/YEARLY con INTERVAL, COUNT, UNTIL, BYDAY (con ordinal: 2SU, -1FR), BYMONTHDAY, BYMONTH,
EXDATE y excepciones (RECURRENCE-ID). Lo que no entiende (BYSETPOS, BYWEEKNO…) lo muestra solo en su primera fecha."""
import re
import urllib.request
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

# Windows no trae la base de zonas horarias (paquete tzdata): las zonas sin horario de verano de la región se resuelven aquí.
FIXED = {"America/Bogota": -5, "America/Lima": -5, "America/Panama": -5, "America/Guayaquil": -5, "America/Caracas": -4,
         "America/La_Paz": -4, "America/Mexico_City": -6, "UTC": 0, "Etc/UTC": 0, "GMT": 0}
DEFAULT_TZ = timezone(timedelta(hours=-5))
DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
MAX_OCCURRENCES = 2000


def tz(name: str | None):
    if not name:
        return DEFAULT_TZ
    if name in FIXED:
        return timezone(timedelta(hours=FIXED[name]), name)
    if ZoneInfo:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return DEFAULT_TZ


def fetch(url: str, timeout: int = 30) -> str:
    if not url.lower().startswith("https://"):
        raise ValueError("la dirección del calendario debe empezar por https://")
    req = urllib.request.Request(url, headers={"User-Agent": "personal-os-ical/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (https verificado arriba)
        return r.read().decode("utf-8", errors="replace")


def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _prop(line: str) -> tuple[str, dict, str]:
    head, _, value = line.partition(":")
    name, *params = head.split(";")
    return name.upper(), dict(p.split("=", 1) for p in params if "=" in p), value


def _when(value: str, params: dict) -> datetime | date:
    v = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        return date(int(v[:4]), int(v[4:6]), int(v[6:8]))
    dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        return dt.replace(tzinfo=timezone.utc)
    return dt.replace(tzinfo=tz(params.get("TZID")))


def parse(text: str) -> list[dict]:
    """Componentes VEVENT crudos: {uid, summary, description, location, status, start, end, rrule, exdates, recurrence_id}."""
    events, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {"exdates": set()}
        elif line == "END:VEVENT" and cur is not None:
            if cur.get("start") is not None:
                events.append(cur)
            cur = None
        elif cur is not None:
            name, params, value = _prop(line)
            if name == "UID":
                cur["uid"] = value.strip()
            elif name in ("SUMMARY", "DESCRIPTION", "LOCATION"):
                cur[name.lower()] = _unescape(value)
            elif name == "STATUS":
                cur["status"] = value.strip().lower()
            elif name == "DTSTART":
                cur["start"] = _when(value, params)
            elif name == "DTEND":
                cur["end"] = _when(value, params)
            elif name == "DURATION":
                cur["duration"] = _duration(value)
            elif name == "RRULE":
                cur["rrule"] = dict(p.split("=", 1) for p in value.split(";") if "=" in p)
            elif name == "EXDATE":
                for v in value.split(","):
                    cur["exdates"].add(_key(_when(v, params)))
            elif name == "RECURRENCE-ID":
                cur["recurrence_id"] = _when(value, params)
    for ev in events:
        if ev.get("end") is None:
            s = ev["start"]
            ev["end"] = s + ev.get("duration", timedelta(days=1) if not isinstance(s, datetime) else timedelta(0))
    return events


def _duration(v: str) -> timedelta:
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v.strip())
    if not m:
        return timedelta(0)
    sign, w, d, h, mi, s = m.groups()
    td = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(s or 0))
    return -td if sign == "-" else td


def _key(v: datetime | date) -> str:
    """Identidad de una ocurrencia (para EXDATE y RECURRENCE-ID): instante en UTC, o la fecha si es de día completo."""
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return v.strftime("%Y%m%d")


def _nth_weekdays(year: int, month: int, spec: list[tuple[int | None, int]]) -> list[int]:
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    out = []
    for n, wd in spec:
        days = [d for d in range(1, last + 1) if date(year, month, d).weekday() == wd]
        if n is None:
            out += days
        elif -len(days) <= n <= len(days) and n != 0:
            out.append(days[n - 1] if n > 0 else days[n])
    return sorted(set(out))


def _byday(rule: dict) -> list[tuple[int | None, int]]:
    out = []
    for p in filter(None, rule.get("BYDAY", "").split(",")):
        m = re.fullmatch(r"([+-]?\d+)?([A-Z]{2})", p.strip().upper())
        if m and m.group(2) in DAYS:
            out.append((int(m.group(1)) if m.group(1) else None, DAYS[m.group(2)]))
    return out


def _add_months(d: date, n: int) -> tuple[int, int]:
    m = d.month - 1 + n
    return d.year + m // 12, m % 12 + 1


def occurrences(ev: dict, window_start: date, window_end: date) -> list[datetime | date]:
    """Inicios de cada ocurrencia de `ev` que caen en [window_start, window_end] (fechas locales del evento)."""
    start = ev["start"]
    timed = isinstance(start, datetime)
    day0 = start.date() if timed else start
    local = lambda d: datetime.combine(d, start.timetz()) if timed else d  # noqa: E731
    rule = ev.get("rrule")
    if not rule:
        return [start] if window_start <= day0 <= window_end else []
    freq = rule.get("FREQ", "").upper()
    interval = max(1, int(rule.get("INTERVAL", "1") or 1))
    count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
    until = _when(rule["UNTIL"], {}) if rule.get("UNTIL") else None
    until_day = (until.astimezone(start.tzinfo).date() if isinstance(until, datetime) and timed else
                 until.date() if isinstance(until, datetime) else until)
    byday = _byday(rule)
    bymonthday = [int(x) for x in rule.get("BYMONTHDAY", "").split(",") if x.strip().lstrip("-").isdigit()]
    bymonth = [int(x) for x in rule.get("BYMONTH", "").split(",") if x.strip().isdigit()]
    unsupported = any(k in rule for k in ("BYSETPOS", "BYWEEKNO", "BYYEARDAY", "BYHOUR", "BYMINUTE"))
    if unsupported or freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return [start] if window_start <= day0 <= window_end else []

    def candidates():
        step = 0
        while step < 5000:
            if freq == "DAILY":
                d = day0 + timedelta(days=step * interval)
                if (not bymonth or d.month in bymonth) and (not byday or d.weekday() in {w for _, w in byday}):
                    yield d
            elif freq == "WEEKLY":
                week0 = day0 - timedelta(days=day0.weekday()) + timedelta(weeks=step * interval)
                wds = sorted({w for _, w in byday}) or [day0.weekday()]
                for wd in wds:
                    yield week0 + timedelta(days=wd)
            elif freq == "MONTHLY":
                y, m = _add_months(day0, step * interval)
                if bymonth and m not in bymonth:
                    step += 1
                    continue
                yield from _month_days(y, m, byday, bymonthday or ([] if byday else [day0.day]))
            else:  # YEARLY
                y = day0.year + step * interval
                for m in (bymonth or [day0.month]):
                    yield from _month_days(y, m, byday, bymonthday or ([] if byday else [day0.day]))
            step += 1

    out, n = [], 0
    for d in candidates():
        if d < day0:
            continue
        if until_day and d > until_day:
            break
        n += 1
        if count is not None and n > count:
            break
        if d > window_end or n > MAX_OCCURRENCES:
            break
        if d >= window_start:
            out.append(local(d))
    return out


def _month_days(y: int, m: int, byday, bymonthday) -> list[date]:
    last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
    days = set(_nth_weekdays(y, m, byday)) if byday else set()
    for md in bymonthday:
        d = md if md > 0 else last + md + 1
        if 1 <= d <= last:
            days.add(d)
    return [date(y, m, d) for d in sorted(days)]


def _google(v: datetime | date) -> dict:
    return {"dateTime": v.isoformat()} if isinstance(v, datetime) else {"date": v.isoformat()}


def expand(raw: list[dict], window_start: date, window_end: date) -> list[dict]:
    """Eventos (con recurrencias desplegadas) en la forma de la API de Google Calendar."""
    overrides = {(e.get("uid"), _key(e["recurrence_id"])): e for e in raw if e.get("recurrence_id") is not None}
    out = []
    for ev in raw:
        if ev.get("recurrence_id") is not None:
            continue
        base = (ev.get("uid") or "").split("@")[0]
        span = ev["end"] - ev["start"]
        for occ in occurrences(ev, window_start, window_end):
            k = _key(occ)
            if k in ev["exdates"]:
                continue
            src, s, e = ev, occ, occ + span
            if ev.get("rrule"):
                ov = overrides.get((ev.get("uid"), k))
                if ov:
                    src, s, e = ov, ov["start"], ov["end"]
            eid = f"{base}_{k}" if ev.get("rrule") else base
            out.append({"id": eid, "summary": src.get("summary") or "", "description": src.get("description") or "",
                        "location": src.get("location"), "status": src.get("status") or "confirmed",
                        "start": _google(s), "end": _google(e)})
    # excepciones movidas a fechas del rango cuyo original quedó fuera
    seen = {o["id"] for o in out}
    for (uid, k), ov in overrides.items():
        eid = f"{(uid or '').split('@')[0]}_{k}"
        sd = ov["start"].date() if isinstance(ov["start"], datetime) else ov["start"]
        if eid not in seen and window_start <= sd <= window_end:
            out.append({"id": eid, "summary": ov.get("summary") or "", "description": ov.get("description") or "",
                        "location": ov.get("location"), "status": ov.get("status") or "confirmed",
                        "start": _google(ov["start"]), "end": _google(ov["end"])})
    return sorted(out, key=lambda e: e["start"].get("dateTime") or e["start"].get("date"))


def flat(ev: dict) -> dict:
    """Evento con start/end como texto ISO (lo que espera `coursera.parse`)."""
    g = lambda v: v.get("dateTime") or v.get("date")  # noqa: E731
    return {**ev, "start": g(ev["start"]), "end": g(ev["end"])}


def read(url: str, window_start: date, window_end: date) -> list[dict]:
    text = fetch(url)
    if "BEGIN:VCALENDAR" not in text[:2000]:  # una página de error o de inicio de sesión no es un calendario vacío
        raise ValueError("la respuesta no es un calendario iCal (¿se restableció la dirección secreta?)")
    return expand(parse(text), window_start, window_end)

