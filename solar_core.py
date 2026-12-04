"""SOFAR HYD 5000-EP + SOLARMAN LSW3: monitor local sin escrituras Modbus.

Registrador y escalas contrastadas con lecturas reales del propietario y mapa
comunitario sofar_g3. Todas las lecturas son Modbus función 03.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "datos" / "solar.db"
CONFIG_PATH = BASE / "config.json"

FIELDS = (
    "state", "grid_hz", "grid_v", "grid_signed_w", "pv1_w", "pv2_w",
    "pv_total_w", "battery_soc", "battery_w", "load_w",
    "pv_today_kwh", "load_today_kwh", "import_today_kwh", "export_today_kwh",
)


def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as f:
        cfg = json.load(f)
    if int(cfg["poll_seconds"]) < 30:
        raise ValueError("El intervalo de muestreo debe ser >= 30 segundos")
    if cfg.get("ollama_url", "").rstrip("/") not in ("http://127.0.0.1:11434", "http://localhost:11434"):
        raise ValueError("Por seguridad, esta versión solo conecta a Ollama en localhost")
    return cfg


def load_env() -> dict:
    """Carga .env sin crear dependencias adicionales; no registra secretos."""
    result = {}
    path = BASE / ".env"
    if path.exists():
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip().strip('"').strip("'")
    return result


def signed16(value: int) -> int:
    return value - 65536 if value > 32767 else value


def combine32(hi: int, lo: int) -> int:
    return (hi << 16) | lo


def now_str(epoch: int | None = None) -> str:
    return datetime.fromtimestamp(epoch or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def db_connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=10000")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS samples (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts INTEGER NOT NULL,
      state INTEGER, grid_hz REAL, grid_v REAL, grid_signed_w REAL,
      pv1_w REAL, pv2_w REAL, pv_total_w REAL,
      battery_soc REAL, battery_w REAL, load_w REAL,
      pv_today_kwh REAL, load_today_kwh REAL,
      import_today_kwh REAL, export_today_kwh REAL,
      partial_errors TEXT DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
    CREATE TABLE IF NOT EXISTS events (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts INTEGER NOT NULL, kind TEXT NOT NULL, level TEXT NOT NULL,
      message TEXT NOT NULL, is_recovery INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
    CREATE TABLE IF NOT EXISTS alert_states (
      kind TEXT PRIMARY KEY, active INTEGER NOT NULL DEFAULT 0,
      streak INTEGER NOT NULL DEFAULT 0,
      last_try INTEGER NOT NULL DEFAULT 0,
      notified INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS meta (
      key TEXT PRIMARY KEY, value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS notification_outbox (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts INTEGER NOT NULL,
      message TEXT NOT NULL,
      last_try INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0
    );
    """)
    db.commit()
    return db


def read_modbus(cfg: dict, cycle: int = 0) -> dict:
    """Abre el registrador, lee exclusivamente holding registers (FC03) y cierra."""
    from pysolarmanv5 import PySolarmanV5

    logger = PySolarmanV5(
        cfg["logger_ip"], int(cfg["logger_serial"]),
        port=int(cfg.get("logger_port", 8899)),
        mb_slave_id=int(cfg.get("modbus_slave_id", 1)),
        socket_timeout=int(cfg.get("socket_timeout_seconds", 7)),
    )
    errors: list[str] = []

    def reg(addr: int, count: int = 1):
        try:
            vals = logger.read_holding_registers(register_addr=addr, quantity=count)
            if len(vals) != count:
                raise ValueError("Número inesperado de registros")
            return vals if count > 1 else vals[0]
        except Exception as exc:
            errors.append(f"0x{addr:04X}: {type(exc).__name__}: {exc}")
            return None

    try:
        state = reg(0x0404)
        freq = reg(0x0484)
        gridv = reg(0x048D)
        grid = reg(0x0488)
        pv1 = reg(0x0586)
        pv2 = reg(0x0589)
        soc = reg(0x0608)
        bat = reg(0x0606)
        load = reg(0x04AF)
        # Contadores de energía: una lectura menos frecuente para cuidar el logger.
        energy = {}
        if cycle % max(1, int(cfg.get("poll_energy_every_cycles", 5))) == 0:
            for k, addr in (
                ("pv_today_kwh", 0x0684),
                ("load_today_kwh", 0x0688),
                ("import_today_kwh", 0x068C),
                ("export_today_kwh", 0x0690),
            ):
                pair = reg(addr, 2)
                energy[k] = round(combine32(*pair) * 0.01, 2) if pair is not None else None
        else:
            energy = {k: None for k in (
                "pv_today_kwh", "load_today_kwh", "import_today_kwh", "export_today_kwh"
            )}
    finally:
        logger.disconnect()

    # Un solo dato correcto no basta para considerar válida la lectura.
    if sum(v is not None for v in (state, freq, gridv, grid, pv1, pv2, soc, bat, load)) < 6:
        raise RuntimeError("Demasiados registros fallidos: " + "; ".join(errors[:3]))

    pv1w = pv1 * 10 if pv1 is not None else None
    pv2w = pv2 * 10 if pv2 is not None else None
    return {
        "ts": int(time.time()),
        "state": state,
        "grid_hz": freq * 0.01 if freq is not None else None,
        "grid_v": gridv * 0.1 if gridv is not None else None,
        "grid_signed_w": signed16(grid) * 10 if grid is not None else None,
        "pv1_w": pv1w,
        "pv2_w": pv2w,
        "pv_total_w": pv1w + pv2w if pv1w is not None and pv2w is not None else None,
        "battery_soc": soc,
        "battery_w": signed16(bat) * 10 if bat is not None else None,
        "load_w": load * 10 if load is not None else None,
        "partial_errors": "; ".join(errors)[:1000],
        **energy,
    }


def store_sample(db: sqlite3.Connection, reading: dict):
    keys = ["ts", *FIELDS, "partial_errors"]
    db.execute(
        f"INSERT INTO samples ({','.join(keys)}) VALUES ({','.join(['?'] * len(keys))})",
        [reading.get(k) for k in keys],
    )
    db.commit()


def latest_sample(db: sqlite3.Connection) -> dict | None:
    row = db.execute("SELECT * FROM samples ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def recent_samples(db: sqlite3.Connection, since_ts: int) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT * FROM samples WHERE ts>=? ORDER BY ts ASC, id ASC", (since_ts,)
    )]


def latest_value(db: sqlite3.Connection, field: str, day: str | None = None) -> float | None:
    if field not in FIELDS:
        raise ValueError("Campo no permitido")
    if day is not None:
        rows = db.execute(
            f"SELECT ts,{field} AS v FROM samples WHERE {field} IS NOT NULL ORDER BY ts DESC"
        )
        for row in rows:
            if datetime.fromtimestamp(row["ts"]).strftime("%Y-%m-%d") == day:
                return row["v"]
            if datetime.fromtimestamp(row["ts"]).strftime("%Y-%m-%d") < day:
                break
        return None
    row = db.execute(
        f"SELECT {field} AS v FROM samples WHERE {field} IS NOT NULL ORDER BY ts DESC LIMIT 1"
    ).fetchone()
    return row["v"] if row else None


def daily_records(db: sqlite3.Connection, day: str) -> list[dict]:
    # Elegimos por fecha local para que el resumen respete el horario de Windows.
    date = datetime.strptime(day, "%Y-%m-%d").date()
    start = int(datetime.combine(date, datetime.min.time()).timestamp())
    stop = int(datetime.combine(date.fromordinal(date.toordinal()+1), datetime.min.time()).timestamp())
    return [dict(r) for r in db.execute(
        "SELECT * FROM samples WHERE ts >= ? AND ts < ? ORDER BY ts ASC", (start, stop)
    )]


def summary(db: sqlite3.Connection, day: str) -> dict:
    rows = daily_records(db, day)
    ret: dict[str, Any] = {"date": day, "readings": len(rows)}
    for k in ("pv_today_kwh", "load_today_kwh", "import_today_kwh", "export_today_kwh"):
        vals = [r[k] for r in rows if r[k] is not None]
        ret[k] = vals[-1] if vals else None
    loads = [r["load_w"] for r in rows if r["load_w"] is not None]
    ret["max_load_w"] = max(loads) if loads else None
    socs = [r["battery_soc"] for r in rows if r["battery_soc"] is not None]
    ret["last_soc"] = socs[-1] if socs else None
    ret["alerts"] = db.execute(
        "SELECT COUNT(*) FROM events WHERE ts >= ? AND ts <= ? AND is_recovery = 0",
        (rows[0]["ts"] if rows else 0, rows[-1]["ts"] if rows else 0),
    ).fetchone()[0] if rows else 0
    return ret


def get_meta(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def put_meta(db: sqlite3.Connection, key: str, value: str):
    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    db.commit()


def evaluate(db: sqlite3.Connection, reading: dict, cfg: dict) -> list[tuple[str, bool, str, str]]:
    """Devuelve reglas como (clave, condición, gravedad, mensaje).

    Sólo métricas presentes, sin inferir averías de valores ausentes.
    """
    rules = []
    soc = reading.get("battery_soc")
    if cfg.get("enable_soc_alert", True) and soc is not None:
        rules.append(("soc_bajo", soc < cfg["battery_soc_low_pct"], "warning",
            f"Batería baja: {soc:.0f}% (umbral {cfg['battery_soc_low_pct']}%)."))
    load = reading.get("load_w")
    if cfg.get("enable_high_load_alert", True) and load is not None:
        rules.append(("consumo_alto", load > cfg["load_high_watts"], "warning",
            f"Consumo elevado sostenido: {load:.0f} W (umbral {cfg['load_high_watts']} W)."))
    volts = reading.get("grid_v")
    if cfg.get("enable_voltage_alert", True) and volts is not None:
        out = volts < cfg["grid_voltage_min"] or volts > cfg["grid_voltage_max"]
        rules.append(("tension_fuera_rango", out, "warning",
            f"Tensión de red fuera del rango configurado: {volts:.1f} V."))
    hz = reading.get("grid_hz")
    if cfg.get("enable_frequency_alert", True) and hz is not None:
        out = hz < cfg["grid_frequency_min"] or hz > cfg["grid_frequency_max"]
        rules.append(("frecuencia_fuera_rango", out, "warning",
            f"Frecuencia de red fuera del rango configurado: {hz:.2f} Hz."))
    # La noche no justifica alertas por PV=0. Sin meteorología validada no las emitimos.
    # No se interpreta el código 0x0404 como alarma RelayFail.
    if cfg.get("enable_night_baseline_alert", False) and load is not None:
        hour = datetime.fromtimestamp(reading["ts"]).hour
        if 1 <= hour < 5:
            prior = recent_samples(db, reading["ts"] - 8 * 86400)
            hist = [r["load_w"] for r in prior
                    if r.get("load_w") is not None
                    and 1 <= datetime.fromtimestamp(r["ts"]).hour < 5
                    and datetime.fromtimestamp(r["ts"]).date() < datetime.fromtimestamp(reading["ts"]).date()]
            if len(hist) >= 75:  # varios días / evita alertas prematuras
                hist.sort()
                median = hist[len(hist) // 2]
                out = load > median * cfg["night_baseline_multiplier"] and load > median + cfg["night_baseline_min_extra_watts"]
                rules.append(("consumo_nocturno", out, "info", f"Consumo nocturno {load:.0f} W frente a mediana histórica {median:.0f} W."))
    return rules


def event(db: sqlite3.Connection, kind: str, level: str, message: str, recovery: bool = False) -> None:
    db.execute(
        "INSERT INTO events(ts,kind,level,message,is_recovery) VALUES(?,?,?,?,?)",
        (int(time.time()), kind, level, message, int(recovery)),
    )
    db.commit()


def update_alert_state(db: sqlite3.Connection, kind: str, bad: bool, required: int, level: str, message: str) -> list[dict]:
    """Tres lecturas consecutivas por defecto, con recuperación y persistencia SQLite."""
    row = db.execute("SELECT * FROM alert_states WHERE kind=?", (kind,)).fetchone()
    active = bool(row["active"]) if row else False
    streak = int(row["streak"]) if row else 0
    notices = []
    if bad:
        streak += 1
        if streak >= required and not active:
            active = True
            event(db, kind, level, message)
            notices.append({"kind": kind, "level": level, "message": message, "recovery": False})
    else:
        streak = 0
        if active:
            active = False
            recovery = f"Resuelta la condición: {kind.replace('_', ' ')}. Últimas medidas dentro de rango."
            event(db, kind, "ok", recovery, recovery=True)
            notices.append({"kind": kind, "level": "ok", "message": recovery, "recovery": True})
    db.execute(
        "INSERT INTO alert_states(kind,active,streak,last_try,notified) VALUES(?,?,?,0,0) "
        "ON CONFLICT(kind) DO UPDATE SET active=excluded.active, streak=excluded.streak",
        (kind, int(active), streak),
    )
    db.commit()
    return notices


def enqueue_notification(db: sqlite3.Connection, message: str):
    db.execute("INSERT INTO notification_outbox(ts,message) VALUES(?,?)", (int(time.time()), message))
    db.commit()


def pending_notifications(db: sqlite3.Connection, limit: int = 5) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT * FROM notification_outbox WHERE last_try=0 OR last_try<=? ORDER BY id ASC LIMIT ?",
        (int(time.time()) - 600, limit),
    )]


def notification_attempt(db: sqlite3.Connection, ident: int, sent: bool):
    if sent:
        db.execute("DELETE FROM notification_outbox WHERE id=?", (ident,))
    else:
        db.execute("UPDATE notification_outbox SET last_try=?,attempts=attempts+1 WHERE id=?", (int(time.time()), ident))
    db.commit()
