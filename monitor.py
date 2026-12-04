"""Monitor solar 24/7: primero alertas por reglas, después Qwen opcional."""
from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from solar_core import (
    BASE, db_connect, evaluate, latest_sample, load_config, now_str,
    put_meta, get_meta, read_modbus, store_sample, update_alert_state,
    enqueue_notification, pending_notifications, notification_attempt,
)
from alertas_inteligentes_v12 import evaluate_extra, maybe_backup_soc_notice
from notificaciones import send_alert, send_summary, send_text, format_alert


def setup_log(cfg):
    folder = BASE / "logs"
    folder.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    file_handler = RotatingFileHandler(folder / "monitor.log", maxBytes=3_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    logging.basicConfig(level=getattr(logging, cfg.get("log_level", "INFO"), logging.INFO),
                        handlers=[file_handler, console], force=True)


def notify(db_for_notice, cfg, notices, reading):
    for notice in notices:
        logging.info("ALERTA: %s", notice["message"])
        sent = send_alert(cfg, notice, reading)
        if cfg.get("telegram_enabled") and not sent:
            enqueue_notification(db_for_notice, format_alert(cfg, notice))


def notify_comm(db, cfg, failure: bool, message: str, reading=None):
    notices = update_alert_state(db, "conexion_solarman", failure,
                                 max(1, int(cfg["alert_consecutive_samples"])),
                                 "critical", message)
    notify(db, cfg, notices, reading)


def run_once(db, cfg, cycle: int, alerts: bool = True):
    last = latest_sample(db)
    try:
        reading = read_modbus(cfg, cycle)
    except Exception as exc:
        logging.error("Error de lectura: %s", exc)
        if alerts:
            minutes = int(cfg.get("comm_lost_after_minutes", 15))
            since = int(time.time()) - (last["ts"] if last else int(get_meta(db, "started_ts", str(int(time.time())))))
            notify_comm(db, cfg, since >= minutes * 60,
                        f"Sin lecturas válidas del registrador durante al menos {minutes} min."
                        " Comprueba logger, Wi-Fi y alimentación.")
        return False

    store_sample(db, reading)
    logging.info("FV=%sW | consumo=%sW | red=%sW | batería=%s%% | %s",
                 reading["pv_total_w"], reading["load_w"],
                 reading["grid_signed_w"], reading["battery_soc"], now_str(reading["ts"]))
    if reading.get("partial_errors"):
        logging.warning("Lectura parcial: %s", reading["partial_errors"])
    if alerts:
        notify_comm(db, cfg, False, "Conectividad SOLARMAN restablecida.", reading)
        for kind, bad, level, message in (evaluate(db, reading, cfg) + evaluate_extra(db, reading, cfg)):
            notices = update_alert_state(db, kind, bad,
                                         max(1, int(cfg["alert_consecutive_samples"])),
                                         level, message)
            notify(db, cfg, notices, reading)
    # Evaluación diaria del SOC para respaldo: 1 aviso/día, sin invocar Qwen.
    if alerts:
        for extra in maybe_backup_soc_notice(db, reading, cfg):
            notify(db, cfg, [extra], None)
    return True



def retry_notifications(db, cfg):
    """Reintenta Telegram cada >= 10 min si hubo un fallo de Internet.

    Conserva el texto y su hora original; el envío atrasado no se confunde
    con una incidencia que acabamos de detectar.
    """
    if not cfg.get("telegram_enabled"):
        return
    for pending in pending_notifications(db, limit=3):
        sent = send_text(cfg, "[AVISO PENDIENTE]\n" + pending["message"])
        notification_attempt(db, pending["id"], sent)


def maybe_summary(db, cfg):
    if not cfg.get("daily_summary_enabled", True):
        return
    now = datetime.now()
    target = cfg.get("daily_summary_time", "22:00")
    if now.strftime("%H:%M") < target:
        return
    today = now.strftime("%Y-%m-%d")
    if get_meta(db, "last_daily_summary") == today:
        return
    if not cfg.get("telegram_enabled", False):
        return
    if send_summary(cfg, db, today):
        put_meta(db, "last_daily_summary", today)
        logging.info("Resumen diario enviado: %s", today)


def main():
    parser = argparse.ArgumentParser(description="Monitor Solar IA local — SOFAR HYD 5000-EP")
    parser.add_argument("--once", action="store_true", help="Una lectura sin generar alertas")
    args = parser.parse_args()
    cfg = load_config()
    setup_log(cfg)
    db = db_connect()
    if not get_meta(db, "started_ts"):
        put_meta(db, "started_ts", str(int(time.time())))
    logging.info("Monitor iniciado. Registrador %s; intervalo %ss; Telegram %s",
                 cfg["logger_ip"], cfg["poll_seconds"],
                 "ACTIVO" if cfg.get("telegram_enabled") else "pendiente de configurar")
    try:
        if args.once:
            ok = run_once(db, cfg, 0, alerts=False)
            if ok:
                print(f"\nLectura guardada correctamente en {BASE / 'datos' / 'solar.db'}")
            else:
                raise SystemExit(2)
            return
        cycle = 0
        while True:
            start = time.monotonic()
            run_once(db, cfg, cycle, alerts=True)
            retry_notifications(db, cfg)
            maybe_summary(db, cfg)
            cycle += 1
            elapsed = time.monotonic() - start
            time.sleep(max(1, cfg["poll_seconds"] - elapsed))
    except KeyboardInterrupt:
        logging.info("Monitor detenido por el usuario")
    finally:
        db.close()


if __name__ == "__main__":
    main()
