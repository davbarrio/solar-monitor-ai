"""Alertas no invasivas para el MonitorSolar IA.

No se conecta al inversor; solo usa lecturas SQLite previamente recopiladas.
Meteorologia OPCIONAL via Open-Meteo con consentimiento en config.json.
Las alertas de produccion FV son orientativas, no diagnósticos de avería.
"""
from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median

from solar_core import BASE, daily_records, event, get_meta, put_meta


def _get_rows(db, since: int, until: int, columns: str):
    return [dict(r) for r in db.execute(
        f"SELECT {columns} FROM samples WHERE ts>=? AND ts<? ORDER BY ts", (since, until)
    )]


def _hist_night_baseline(db, ts: int, hour: int, cfg: dict) -> tuple[float | None, int]:
    """Mediana de medianas por noche, misma hora, solo días previos."""
    today = datetime.fromtimestamp(ts).date()
    days = max(3, min(30, int(cfg.get('night_reference_days', 14))))
    rows = _get_rows(db, ts - (days + 1) * 86400, ts, 'ts,load_w')
    by_day: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        when = datetime.fromtimestamp(r['ts'])
        if when.date() >= today or r['load_w'] is None or when.hour != hour:
            continue
        by_day[when.date().isoformat()].append(float(r['load_w']))
    day_medians = [median(vals) for vals in by_day.values() if len(vals) >= 15]
    if len(day_medians) < 3:
        return None, len(day_medians)
    return float(median(day_medians)), len(day_medians)


def _weather_hourly(cfg: dict) -> dict[str, float] | None:
    """Estimación horaria de irradiancia, con caché de 1h. Nunca obligatoria."""
    if not cfg.get('enable_solar_performance_alert', False):
        return None
    lat = cfg.get('meteo_latitude')
    lon = cfg.get('meteo_longitude')
    if lat is None or lon is None:
        return None
    try:
        lat, lon = float(lat), float(lon)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
    except (TypeError, ValueError):
        return None
    cache = BASE / 'datos' / 'meteo_irradiancia_cache.json'
    try:
        cached = json.loads(cache.read_text(encoding='utf-8'))
        if (time.time() - cached['obtained'] < 3600 and
            cached['lat'] == lat and cached['lon'] == lon):
            return cached['hourly']
    except (OSError, KeyError, ValueError, TypeError):
        pass
    try:
        import requests
        resp = requests.get('https://api.open-meteo.com/v1/forecast', params={
            'latitude': lat, 'longitude': lon,
            'hourly': 'shortwave_radiation_instant',
            'past_days': 14, 'forecast_days': 1,
            'timezone': 'auto'
        }, timeout=12)
        resp.raise_for_status()
        v = resp.json()['hourly']
        vals = {t: float(w) for t, w in zip(v['time'], v['shortwave_radiation_instant']) if w is not None}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({'obtained': time.time(), 'lat': lat,
            'lon': lon, 'hourly': vals}), encoding='utf-8')
        return vals
    except Exception as exc:
        logging.warning('Meteorología no disponible; se omite alarma FV: %s', exc)
        return None


def _solar_rule(db, reading: dict, cfg: dict):
    """Comparativa solar robusta con demanda real e irradiancia estimada.

    Bajo vertido cero, PV baja con demanda baja es NORMAL: no alertar.
    No emitir avisos sin 3 días de mediciones comparables ni referencia meteo.
    """
    if not cfg.get('enable_solar_performance_alert', False):
        return None
    rated = cfg.get('pv_installed_kwp')
    lat, lon = cfg.get('meteo_latitude'), cfg.get('meteo_longitude')
    try:
        rated = float(rated)
        if rated <= 0 or rated > 100 or lat is None or lon is None:
            return None
    except (TypeError, ValueError):
        return None
    tm = datetime.fromtimestamp(reading['ts'])
    # Solo horas centrales con suficiente irradiancia y demanda real.
    hour = tm.hour
    if not 10 <= hour <= 16:
        return ('rendimiento_solar', False, 'info', 'Fin del periodo de comparación solar.')
    pv = reading.get('pv_total_w')
    load = reading.get('load_w')
    grid = reading.get('grid_signed_w')
    soc = reading.get('battery_soc')
    if any(v is None for v in (pv, load, grid, soc)):
        return None
    grid_import = grid * cfg.get('grid_signed_import_multiplier', -1)
    if load < 700 or grid_import < 300 or soc >= 90:
        # En vertido cero la producción puede estar limitada por demanda.
        return ('rendimiento_solar', False, 'info', 'No hay demanda o condiciones de comparación solar.')
    wx = _weather_hourly(cfg)
    if not wx:
        return None
    key = tm.strftime('%Y-%m-%dT%H:00')
    irradiance = wx.get(key)
    if irradiance is None or irradiance < float(cfg.get('solar_min_irradiance_wm2', 350)):
        return ('rendimiento_solar', False, 'info', 'Irradiancia estimada insuficiente para comparar.')
    rows = _get_rows(db, reading['ts'] - 15*86400, reading['ts'],
        'ts,pv_total_w,load_w,grid_signed_w')
    today = tm.date()
    by_day: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        h = datetime.fromtimestamp(r['ts'])
        if h.date() == today or abs(h.hour - hour) > 1:
            continue
        if r['pv_total_w'] is None or r['load_w'] is None or r['grid_signed_w'] is None:
            continue
        if r['load_w'] < 700 or r['grid_signed_w'] * cfg.get('grid_signed_import_multiplier', -1) < 250:
            continue
        irr = wx.get(h.strftime('%Y-%m-%dT%H:00'))
        if irr is not None and irr >= 250:
            by_day[h.date().isoformat()].append(float(r['pv_total_w']) / irr)
    # Mediana de relaciones FV/irradiancia por día, reduce sesgo por muestreo desigual.
    daily = [median(ratios) for ratios in by_day.values() if len(ratios) >= 12]
    if len(daily) < 3:
        return None
    expected = min(rated * 1000, median(daily) * irradiance)
    if expected < float(cfg.get('solar_min_expected_w', 500)):
        return None
    frac = float(cfg.get('solar_underperformance_ratio', 0.40))
    problem = pv < expected * frac
    desc = (f'Posible baja producción FV: {pv:.0f} W frente a ~{expected:.0f} W '
        f'estimados con {len(daily)} días históricos y radiación meteorológica aproximada '
        f'({irradiance:.0f} W/m²). La casa demanda {load:.0f} W y la red importa '
        f'{grid_import:.0f} W. Verifica en SOLARMAN y las condiciones reales; no es diagnóstico de avería.')
    return ('rendimiento_solar', problem, 'info', desc)


def evaluate_extra(db, reading: dict, cfg: dict) -> list[tuple[str, bool, str, str]]:
    """Alertas con datos suficientes, sin duplicarlas y con recuperación."""
    rules = []
    when = datetime.fromtimestamp(reading['ts'])
    load = reading.get('load_w')
    if cfg.get('enable_intelligent_night_alert', False):
        if 0 <= when.hour < 6 and load is not None:
            baseline, n = _hist_night_baseline(db, reading['ts'], when.hour, cfg)
            if baseline is not None:
                factor = float(cfg.get('night_baseline_multiplier', 1.8))
                delta = float(cfg.get('night_baseline_min_extra_watts', 150))
                bad = load > baseline * factor and load > baseline + delta
                rules.append(('consumo_nocturno_historico', bad, 'warning',
                    f'Consumo nocturno {load:.0f} W vs. {baseline:.0f} W de mediana '
                    f'de esta misma hora en {n} noches anteriores. Comprueba aparatos conectados.'))
        else:
            # Permitir recuperación fuera de horario, si la alarma anterior quedó abierta.
            rules.append(('consumo_nocturno_historico', False, 'info', 'Fin de franja nocturna'))
    pv_rule = _solar_rule(db, reading, cfg)
    if pv_rule:
        rules.append(pv_rule)
    return rules


def maybe_backup_soc_notice(db, reading: dict, cfg: dict) -> list[dict]:
    """Una valoración de reserva por día; no afirma que exista avería."""
    if not cfg.get('enable_backup_soc_alert', False):
        return []
    tm = datetime.fromtimestamp(reading['ts'])
    target_hour = int(cfg.get('backup_check_hour', 19))
    if tm.hour < target_hour or tm.hour > 23:
        return []
    day = tm.strftime('%Y-%m-%d')
    if get_meta(db, 'last_backup_soc_check') == day:
        return []
    target = float(cfg.get('backup_soc_target_pct', 95))
    recent = db.execute('SELECT battery_soc FROM samples WHERE ts>=? AND ts<=? AND battery_soc IS NOT NULL',
        (reading['ts'] - 12 * 60, reading['ts'])).fetchall()
    if len(recent) < 3:
        return []
    measured = median([float(x['battery_soc']) for x in recent])
    put_meta(db, 'last_backup_soc_check', day)
    if measured >= target:
        return []
    msg = (f'Reserva de batería al cierre del día: {measured:.0f}% '
           f'(objetivo orientativo de respaldo: {target:.0f}%). '
           'No demuestra un fallo: comprueba la evolución del SOC y el modo de respaldo configurado.')
    event(db, 'reserva_bateria_diaria', 'info', msg)
    return [{'kind': 'reserva_bateria_diaria', 'level': 'info',
             'message': msg, 'recovery': False}]


def gap_analysis(db, day: str, poll_seconds: int = 120) -> dict:
    rows = daily_records(db, day)
    ts = [int(x['ts']) for x in rows]
    gaps = []
    min_gap = max(600, 4 * poll_seconds)
    for a,b in zip(ts, ts[1:]):
        if b - a > min_gap:
            gaps.append({'desde': datetime.fromtimestamp(a).strftime('%Y-%m-%d %H:%M'),
                'hasta': datetime.fromtimestamp(b).strftime('%Y-%m-%d %H:%M'),
                'minutos': round((b-a)/60, 1)})
    if not ts:
        return {'lecturas': 0, 'cobertura_pct': 0, 'huecos': [], 'mayor_hueco_min': None}
    midnight = datetime.fromtimestamp(ts[0]).replace(hour=0, minute=0, second=0, microsecond=0)
    # Esperadas desde medianoche al momento de la última muestra disponible.
    expected = max(1, int((ts[-1] - midnight.timestamp())/poll_seconds) + 1)
    return {'lecturas': len(ts), 'esperadas_hasta_ultima_lectura': expected,
        'cobertura_pct': round(min(100.0, len(ts)/expected * 100), 1),
        'huecos': gaps, 'mayor_hueco_min': max((x['minutos'] for x in gaps), default=0)}


def coverage_note(db, day: str, cfg: dict) -> str:
    d = gap_analysis(db, day, max(30, int(cfg.get('poll_seconds', 120))))
    if not d['lecturas']:
        return '\nNo hay lecturas de este día.'
    s = f"\nCobertura registro: ~{d['cobertura_pct']}% ({d['lecturas']}/{d['esperadas_hasta_ultima_lectura']} lecturas estimadas hasta última muestra)."
    if d['huecos']:
        s += f"\n⚠️ Hay {len(d['huecos'])} interrupciones >10 min; tramo mayor: {d['mayor_hueco_min']:.0f} min. La gráfica no une intervalos sin datos."
    if d['cobertura_pct'] < 85:
        s += '\n⚠️ Histórico incompleto: interpreta con cautela los máximos y las comparaciones de potencia.'
    energy_rows = [r for r in daily_records(db,day) if r.get('pv_today_kwh') is not None]
    if energy_rows:
        latest = datetime.fromtimestamp(energy_rows[-1]['ts']).strftime('%H:%M')
        s += f'\nÚltimo refresco de contadores diarios: ~{latest} (no necesariamente la hora de envío).'
    return s


def split_time_series(rows: list[dict], field: str, gap_seconds: int = 600):
    """Devuelve tramos continuos; nunca une ausencias de datos."""
    sections, section = [], []
    prev_ts = None
    for r in rows:
        ts, v = r['ts'], r.get(field)
        if (v is None or (prev_ts is not None and ts - prev_ts > gap_seconds)) and section:
            sections.append(section)
            section = []
        if v is not None:
            section.append((datetime.fromtimestamp(ts), float(v)))
        prev_ts = ts
    if section:
        sections.append(section)
    return sections


def make_chart_gap_aware(db, day: str) -> Path | None:
    rows = daily_records(db, day)
    if len(rows) < 2:
        return None
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.dates import DateFormatter, AutoDateLocator

    fig, ax = plt.subplots(figsize=(11,4.7))
    for field, name in [('pv_total_w', 'Solar (W)'), ('load_w', 'Consumo (W)')]:
        for idx, seg in enumerate(split_time_series(rows, field, 600)):
            if len(seg) >= 2:
                ax.plot([v[0] for v in seg], [v[1] for v in seg],
                        linewidth=1.5 if field=='pv_total_w' else 1.2,
                        label=name if idx==0 else None)
    a = gap_analysis(db, day)
    for gap in a['huecos'][:12]:
        ax.axvspan(datetime.fromisoformat(gap['desde']),
                   datetime.fromisoformat(gap['hasta']), alpha=0.08, color='orange')
    ax.set_ylabel('Potencia (W)')
    ax.set_title(f'Producción FV y consumo · {day} · cobertura estimada {a["cobertura_pct"]}%')
    ax.grid(True, alpha=0.25)
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(handles, labels, loc='upper right')
    ax.xaxis.set_major_locator(AutoDateLocator())
    ax.xaxis.set_major_formatter(DateFormatter('%H:%M'))
    fig.autofmt_xdate()
    fig.text(0.01, 0.012, 'Franjas sombreadas = interrupciones de adquisición; no se interpolan datos.', fontsize=8)
    out = BASE / 'informes' / f'grafica_{day}.png'
    out.parent.mkdir(exist_ok=True, parents=True)
    fig.tight_layout(rect=(0,0.035,1,1))
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out
