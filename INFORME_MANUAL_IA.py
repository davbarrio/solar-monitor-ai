"""Informe solar manual (lectura SQLite + Qwen local + Telegram opcional).

Compatible con Monitor Solar IA v1.0 y Asesor Energético v1.1.
No hace consultas ni escrituras Modbus. No cambia la configuración diaria.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

from solar_core import db_connect, latest_sample, load_config, summary
from analisis_solar import informe_contexto, valoracion_verificable
from notificaciones import ai_explain, send_text, make_chart, send_photo


def kwh(value):
    return f"{value:.2f} kWh" if value is not None else "sin datos suficientes"


def prepare_report(db, cfg):
    """Interfaz compatible con BOT_COMANDOS_TELEGRAM.py de la v1.3."""
    from asesor_energetico_v14 import generar_informe
    last = latest_sample(db)
    if last is None:
        raise RuntimeError("Todavía no hay mediciones en datos/solar.db")
    hechos, informe, consejos = generar_informe(db, cfg, last, usar_qwen=True)
    return hechos["day"], informe, consejos


def main():
    parser = argparse.ArgumentParser(description="Informe solar bajo demanda")
    parser.add_argument("--telegram", action="store_true", help="Enviar informe al chat Telegram configurado")
    parser.add_argument("--grafica", action="store_true", help="Adjuntar grafica cuando se envia por Telegram")
    args = parser.parse_args()

    cfg = load_config()
    db = db_connect()
    try:
        day, header, explanation = prepare_report(db, cfg)
        print(header)
        print("\nINTERPRETACION DE QWEN:\n", explanation or "Qwen no ha respondido; se conserva la valoracion basada en reglas.")
        if not args.telegram:
            print("\nModo vista previa: no se ha enviado nada a Telegram.")
            return
        if not cfg.get("telegram_enabled"):
            raise RuntimeError('Activa "telegram_enabled": true en config.json para enviar el informe.')
        if not send_text(cfg, header[:3900]):
            raise RuntimeError("No se pudo enviar el resumen a Telegram. Revisa .env o los logs.")
        if explanation:
            if not send_text(cfg, "🤖 ANALISIS DE QWEN\n" + explanation[:3700]):
                print("Aviso: no se pudo enviar la interpretacion de Qwen")
        if args.grafica:
            graph = make_chart(db, day)
            if graph is not None:
                if not send_photo(cfg, graph, "Grafica solar y consumo (historico disponible)"):
                    print("Aviso: no se pudo enviar la grafica")
            else:
                print("La grafica necesita al menos dos lecturas del dia")
        print("\nInforme manual enviado a Telegram.")
        print("Nota: el resumen programado de las 22:00 sigue activo y puede llegar tambien.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
