"""Informe de energía basado en datos locales y Qwen como selector de prioridades.

No hay conexión al inversor, ni escrituras Modbus, ni cambios en SQLite.
Los datos se obtienen exclusivamente de solar_core.py y datos/solar.db.
La IA no redacta cifras ni afirmaciones: selecciona recomendaciones calculadas.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from solar_core import daily_records, summary

KWH = ("pv_today_kwh", "load_today_kwh", "import_today_kwh", "export_today_kwh")


def _v(value, digits=1):
    return "sin dato" if value is None else f"{float(value):.{digits}f}"


def _round(value, precision=2):
    return None if value is None else round(float(value), precision)


def _relative(cur, baseline):
    if cur is None or baseline is None or baseline <= 0:
        return None
    return round(100 * (cur - baseline) / baseline)


def _get_last_counter(rows: list[dict], field: str, now_ts: int, max_age=2400):
    choices = [(int(r["ts"]), r[field]) for r in rows if r.get(field) is not None and int(r["ts"]) <= now_ts]
    if not choices:
        return None
    ts, value = max(choices, key=lambda x:x[0])
    if now_ts - ts > max_age:
        return None
    return float(value)


def _counter_at_clock(rows: list[dict], field: str, when: datetime, tolerance_seconds=2100):
    """Último contador próximo a la MISMA hora local, no al cierre del día."""
    day = datetime.fromtimestamp(rows[0]["ts"]).date() if rows else None
    if not day:
        return None
    clock = datetime.combine(day, when.time()).timestamp()
    valid = [(abs(float(r["ts"]) - clock), float(r[field]))
             for r in rows if r.get(field) is not None]
    if not valid:
        return None
    diff, value = min(valid, key=lambda x: x[0])
    return value if diff <= tolerance_seconds else None


def _coverage(rows: list[dict], period_minutes=2):
    if not rows:
        return {"readings":0, "largest_gap_minutes":None, "coverage_pct":0}
    times = sorted({int(r["ts"]) for r in rows})
    gaps = [(b-a)/60 for a,b in zip(times,times[1:])]
    expected = max(1, round(1440 / period_minutes))
    return {"readings":len(times),
            "largest_gap_minutes":round(max(gaps),0) if gaps else 0,
            "coverage_pct":min(100, round(100 * len(times) / expected))}


def _complete_day(rows: list[dict], period_minutes=2):
    if not rows:
        return False
    ts = sorted(int(r['ts']) for r in rows)
    early = datetime.fromtimestamp(ts[0]).hour <= 2
    late = datetime.fromtimestamp(ts[-1]).hour >= 21
    gaps = max(((b-a)/60 for a,b in zip(ts, ts[1:])), default=0)
    # Al menos 60% de las lecturas previstas, sin huecos grandes.
    return (early and late and len(ts) >= max(70, 0.6*1440/period_minutes)
            and gaps <= 65)


def _fresh(last, now=None):
    now = time.time() if now is None else now
    return now - int(last['ts']) <= 20*60


def _recommendations(f: dict):
    """Repertorio de recomendaciones verificables; no requiere a Qwen."""
    rec = []
    if f.get('soc') is not None and f['soc'] < 95:
        rec.append(('bateria_reserva',
                    f"La batería está al {f['soc']:.0f} %. Como quieres usarla de respaldo, "
                    "conviene comprobar en SOLARMAN el modo de reserva y si llega al porcentaje que deseas durante el día. No cambies parámetros sin revisar el manual."))
    if f.get('soc_stable'):
        rec.append(('bateria_sin_variacion',
                    "El porcentaje de batería apenas ha variado en las últimas horas registradas. "
                    "Comprueba si permanece en espera por configuración; no se puede deducir una avería solo por ese dato."))
    if f.get('night_alert'):
        rec.append(('consumo_noche',
                    "El consumo nocturno actual supera tu referencia histórica. Revisa si hay aparatos en espera, climatización o electrodomésticos funcionando y confirma si el exceso persiste."))
    if (f.get('daily_load_delta') is not None and f['daily_load_delta'] >= 20):
        rec.append(('consumo_dia',
                    f"El consumo acumulado hasta esta hora supera aproximadamente un {f['daily_load_delta']:.0f} % "
                    "a la mediana de días anteriores a la misma hora. Revisa qué equipos han estado encendidos; es una comparación orientativa."))
    if (f.get('grid_fraction') is not None and f['grid_fraction'] >= 0.7
            and f.get('load_kwh') is not None and f.get('import_kwh') is not None):
        rec.append(('energia_red',
                    f"Según los contadores orientativos, alrededor del {f['grid_fraction']*100:.0f} % "
                    "del consumo registrado hoy se ha cubierto desde la red. Si es posible, desplaza consumos flexibles hacia las horas con generación FV; valida primero estos contadores con SOLARMAN."))
    if f.get('pv_under_reference'):
        rec.append(('solar_revisar',
                    "La producción acumulada es inferior a la de días anteriores a esta misma hora. "
                    "Antes de atribuirlo a las placas, considera nubosidad, sombras, demanda, vertido cero y el estado de las baterías."))
    if f.get('coverage_gap'):
        rec.append(('historico_huecos',
                    "Hay huecos de monitorización en el histórico de hoy. Mantén monitor.py activo tras los reinicios; "
                    "no interpretes una curva incompleta como rendimiento real de todo el día."))
    if not rec:
        rec.append(('seguimiento',
                    "Sigue registrando lecturas y compara días a la misma hora. No se observa ninguna conclusión de ahorro o avería que pueda justificarse solo con los datos actuales."))
    return rec


def analizar(db, cfg: dict, last: dict, now=None) -> dict:
    """Calcula magnitudes y redacta el informe SIN invocar IA."""
    ts = int(last['ts'])
    when = datetime.fromtimestamp(ts)
    day = when.date().isoformat()
    rows = daily_records(db, day)
    s = summary(db, day)
    cfg_period = max(1, int(cfg.get('poll_seconds', 120))//60)
    coverage = _coverage(rows, cfg_period)
    most_recent = max([int(r['ts']) for r in rows], default=ts)
    counters = {field:_get_last_counter(rows,field,most_recent) for field in KWH}
    has_fresh_sample = _fresh(last, now)
    # No comparar un contador de hoy con otro de hace días ni inventar cero.
    past = {k: [] for k in KWH}
    full_pv = []
    complete_count = 0
    hour_load = []
    hour_dates = set()
    night_load = []
    for i in range(1, 15):
        d = when.date() - timedelta(days=i)
        earlier = daily_records(db, d.isoformat())
        if not earlier:
            continue
        for key in KWH:
            snap = _counter_at_clock(earlier, key, when)
            if snap is not None:
                past[key].append((d.isoformat(), snap))
        if _complete_day(earlier, cfg_period):
            complete_count += 1
            pv = _get_last_counter(earlier,'pv_today_kwh',int(earlier[-1]['ts']))
            if pv is not None:
                full_pv.append(pv)
        hourly = [float(r['load_w']) for r in earlier
                  if r.get('load_w') is not None and datetime.fromtimestamp(r['ts']).hour == when.hour]
        if len(hourly) >= 3:
            hour_dates.add(d.isoformat())
            hour_load.append(median(hourly))
        if 0 <= when.hour < 6 or when.hour >= 22:
            night = [float(r['load_w']) for r in earlier if r.get('load_w') is not None
                     and datetime.fromtimestamp(r['ts']).hour == when.hour]
            if len(night) >= 3:
                night_load.append(median(night))

    load_w = last.get('load_w')
    pv_w = last.get('pv_total_w')
    soc = last.get('battery_soc')
    median_hour = median(hour_load) if len(hour_dates) >= 3 else None
    median_night = median(night_load) if len(night_load) >= 3 else None
    ref = {k: (median([v for _,v in past[k]]) if len(past[k]) >= 3 else None)
           for k in KWH}
    daily_load_delta = _relative(counters['load_today_kwh'], ref['load_today_kwh'])
    pv_delta = _relative(counters['pv_today_kwh'], ref['pv_today_kwh'])
    load_inst_delta = _relative(load_w, median_hour)
    night_alert = bool(median_night and load_w is not None and
                       (float(load_w)-median_night)>=150 and float(load_w) > median_night*1.5)
    pv_under_reference = bool(pv_delta is not None and pv_delta <= -25 and
                              (when.hour >= 10 and when.hour <= 20) and
                              counters['pv_today_kwh'] is not None and
                              ref['pv_today_kwh'] is not None and
                              ref['pv_today_kwh'] >= 1.0)
    last_24 = db.execute(
        'SELECT ts,battery_soc FROM samples WHERE ts BETWEEN ? AND ? AND battery_soc IS NOT NULL ORDER BY ts',
        (ts-86400,ts)).fetchall()
    soc_values = [float(r['battery_soc']) for r in last_24]
    soc_stable = bool(len(last_24)>=30 and (last_24[-1]['ts']-last_24[0]['ts'])>8*3600 and
                      max(soc_values)-min(soc_values)<=2)
    # Huecos >25 minutos y muestreo de día parcial; no penalizar necesariamente un reinicio de 5min.
    coverage_gap = bool(coverage['largest_gap_minutes'] is not None and coverage['largest_gap_minutes'] > 25)
    load_kwh = counters['load_today_kwh']
    import_kwh = counters['import_today_kwh']
    grid_fraction = (min(1.0,import_kwh/load_kwh) if load_kwh and import_kwh is not None else None)
    values = dict(day=day, when=when, current_age_min=round(((time.time() if now is None else now) - ts)/60,1),
                  fresh=has_fresh_sample,
                  coverage=coverage, hour=when.hour, load_w=load_w, pv_w=pv_w,
                  soc=soc, battery_w=last.get('battery_w'),
                  grid_w=last.get('grid_signed_w'),
                  pv_kwh=counters['pv_today_kwh'], load_kwh=load_kwh, import_kwh=import_kwh,
                  export_kwh=counters['export_today_kwh'], median_hour=median_hour,
                  hour_comparable_days=len(hour_dates), load_inst_delta=load_inst_delta,
                  night_alert=night_alert, daily_load_delta=daily_load_delta,
                  pv_delta=pv_delta, aligned_days={k:len(v) for k,v in past.items()},
                  ref=ref, complete_days=complete_count,
                  full_pv_days=len(full_pv), full_pv_median=median(full_pv) if len(full_pv)>=3 else None,
                  pv_under_reference=pv_under_reference, soc_stable=soc_stable,
                  coverage_gap=coverage_gap, grid_fraction=grid_fraction,
                  has_data=bool(rows), max_load_w=s.get('max_load_w'))
    values['recomendaciones'] = _recommendations(values)
    return values


def lineas_informe(f:dict, brief=False) -> str:
    """Informe redactado por Python. No puede inventar datos de sensores."""
    when = f['when']
    lines = [f"☀️ BALANCE ENERGÉTICO — {when:%d/%m/%Y} (hasta {when:%H:%M})"]
    if f['current_age_min'] > 20:
        lines.append(f"⚠️ Última lectura hace {f['current_age_min']:.0f} min; los valores pueden estar desactualizados.")
    lines.append("\nENERGÍA ACUMULADA HOY")
    lines.append("• Producción FV: " + (_v(f['pv_kwh'],2)+" kWh" if f['pv_kwh'] is not None else 'sin lectura reciente del contador'))
    lines.append("• Consumo vivienda: " + (_v(f['load_kwh'],2)+" kWh*" if f['load_kwh'] is not None else 'sin lectura reciente del contador'))
    lines.append("• Importada de red: " + (_v(f['import_kwh'],2)+" kWh*" if f['import_kwh'] is not None else 'sin lectura reciente del contador'))
    lines.append("• Exportada: " + (_v(f['export_kwh'],2)+" kWh*" if f['export_kwh'] is not None else 'sin lectura reciente del contador'))
    if f['grid_fraction'] is not None:
        lines.append(f"• Participación de la red: ~{f['grid_fraction']*100:.0f}% del consumo (*orientativo).")
    lines.append("* Contadores de consumo, red y exportación pendientes de contrastar con SOLARMAN; no son datos de facturación.")
    lines.append("\nCOMPARACIÓN CON DÍAS ANTERIORES")
    for key,label in (('pv_today_kwh','Producción'),('load_today_kwh','Consumo'),('import_today_kwh','Importación')):
        n = f['aligned_days'][key]
        current = {'pv_today_kwh':f['pv_kwh'],'load_today_kwh':f['load_kwh'],'import_today_kwh':f['import_kwh']}[key]
        baseline = f['ref'][key]
        delta = _relative(current, baseline)
        if delta is not None:
            sign = '+' if delta >= 0 else ''
            lines.append(f"• {label} hasta {when:%H:%M}: {sign}{delta}% frente a mediana de {n} días a esa misma hora ({baseline:.2f} kWh).")
        elif baseline is not None and baseline == 0 and current is not None:
            lines.append(f"• {label} hasta {when:%H:%M}: {current:.2f} kWh; referencia histórica 0.00 kWh en {n} días. No se puede calcular porcentaje frente a cero.")
        else:
            lines.append(f"• {label}: {n} días con contador comparable a esta hora; hacen falta al menos 3 y lectura de hoy.")
    if f['hour_comparable_days'] >= 3 and f['load_w'] is not None:
        delta = f['load_inst_delta']
        if delta is not None:
            sign = '+' if delta >= 0 else ''
            lines.append(f"• Consumo instantáneo {f['load_w']:.0f} W: {sign}{delta}% respecto a {f['median_hour']:.0f} W de mediana para esta hora (no equivale al consumo diario).")
        else:
            lines.append(f"• Consumo instantáneo {f['load_w']:.0f} W; mediana histórica {f['median_hour']:.0f} W. No se calcula porcentaje con referencia cero.")
    elif f['load_w'] is not None:
        lines.append(f"• Consumo instantáneo: {f['load_w']:.0f} W; todavía no hay tres días comparables a esta hora.")
    lines.append("\nPOTENCIAS Y BATERÍA AHORA")
    if f['pv_w'] is not None:
        if f['pv_w'] == 0 and (when.hour >= 21 or when.hour < 6):
            lines.append("• Solar: 0 W; esperado de noche.")
        else:
            lines.append(f"• Solar: {f['pv_w']:.0f} W instantáneos; no equivalen a kWh acumulados.")
    if f['load_w'] is not None:
        lines.append(f"• Demanda actual: {f['load_w']:.0f} W.")
    if f['soc'] is not None:
        lines.append(f"• Batería: {f['soc']:.0f}% SOC; " +
                     ('por debajo del nivel que deseas para respaldo.' if f['soc'] < 95 else
                      'cerca del nivel deseado de reserva.'))
        if f['soc_stable']:
            lines.append("• El SOC se ha mantenido prácticamente estable en las últimas horas observadas; eso no demuestra que esté cargando.")
    if f['battery_w'] is not None:
        lines.append(f"• Potencia medida de batería: {f['battery_w']:.0f} W (sentido de carga/descarga no validado).")
    if f['max_load_w'] is not None:
        lines.append(f"• Mayor demanda registrada hoy: {f['max_load_w']:.0f} W (puede faltar el máximo real si hubo huecos).")
    c=f['coverage']
    lines.append(f"\nCALIDAD DE DATOS: {c['readings']} lecturas hoy; cobertura aproximada {c['coverage_pct']}% del día completo, hueco máximo {c['largest_gap_minutes'] if c['largest_gap_minutes'] is not None else '?'} min.")
    if c['largest_gap_minutes'] is not None and c['largest_gap_minutes'] > 25:
        lines.append("Hay intervalos sin observaciones; no se interpolan para sacar conclusiones.")
    if not brief:
        lines.append("\nRECOMENDACIONES PRIORITARIAS")
        for _, advice in f['recomendaciones'][:3]:
            lines.append('• '+advice)
    return '\n'.join(lines)


def _qwen_select(cfg:dict, f:dict):
    """Qwen elige códigos; los textos y cifras provienen de Python, no del LLM."""
    if not cfg.get('ai_enabled', False):
        return [], 'Qwen desactivado; recomendaciones calculadas por Python.'
    rec=f['recomendaciones']
    ids=[k for k,_ in rec]
    if len(ids)<2:
        return ids, 'Solo hay una recomendación fundamentada con los datos disponibles.'
    prompt=("Actúas como asesor energético. Elige LOS DOS códigos más importantes "
            "entre la lista de recomendaciones ya calculadas por Python. Responde SOLO "
            "JSON válido como {\"prioridades\":[\"codigo\",\"codigo\"]}. "
            "No inventes códigos, cifras, consumo, cargas, averías ni explicaciones. "
            "Los contadores no están completamente verificados.\n"
            'Opciones: '+json.dumps(ids,ensure_ascii=False)+'\n'
            'Datos observados: '+json.dumps({'soc':f['soc'],'consumo_w':f['load_w'],
              'solar_kwh':f['pv_kwh'],'consumo_kwh':f['load_kwh'],
              'importacion_kwh':f['import_kwh'], 'consumo_dia_delta_pct':f['daily_load_delta'],
              'falta_historico':f['coverage_gap']},ensure_ascii=False))
    try:
        import requests
        resp=requests.post(cfg.get('ollama_url','http://127.0.0.1:11434').rstrip('/')+'/api/generate',
            json={'model':cfg.get('ollama_model','qwen3:0.6b'), 'prompt':prompt,
                  'stream':False,'think':False,'format':'json',
                  'keep_alive':-1,
                  'options':{'num_predict':90,'num_ctx':1024,'temperature':0.0,
                             'num_thread':max(1,int(cfg.get('ai_num_threads',2)))}},
            timeout=int(cfg.get('ollama_timeout_seconds',100)))
        resp.raise_for_status()
        obj=json.loads(resp.json().get('response','{}'))
        raw=obj.get('prioridades',[])
        chosen=[]
        for code in raw if isinstance(raw,list) else []:
            if isinstance(code,str) and code in ids and code not in chosen:
                chosen.append(code)
        if not chosen:
            return ids[:2], 'Qwen no produjo una selección válida; Python mantiene el orden seguro.'
        return chosen[:3], 'Qwen priorizó estas recomendaciones calculadas con datos reales.'
    except Exception as exc:
        logging.warning('Asesor v1.4: Qwen no disponible o devolvió JSON inválido: %s',type(exc).__name__)
        return ids[:2], 'Qwen no respondió; se muestra la priorización calculada por Python.'


def generar_informe(db,cfg,last,usar_qwen=True):
    f=analizar(db,cfg,last)
    texto=lineas_informe(f,brief=True)
    preferred, note=_qwen_select(cfg,f) if usar_qwen else ([], 'No se solicitó Qwen.')
    mapped=dict(f['recomendaciones'])
    if not preferred:
        extra='La recomendación prioritaria ya figura en el informe.'
    else:
        extra='\n'.join('• '+mapped[k] for k in preferred)
    return f, texto, 'RECOMENDACIONES PRIORITARIAS\n'+note+'\n'+extra


def resumen_diario_para_telegram(db,cfg,day):
    rows=daily_records(db,day)
    if not rows:
        return ''
    # Solo se utiliza la última lectura del día solicitado; no se llama a Qwen.
    f=analizar(db,cfg,rows[-1])
    parts=['🧠 Valoración energética basada en lecturas:']
    for key,val,unit in [('pv_kwh',f['pv_kwh'],'kWh FV'),('load_kwh',f['load_kwh'],'kWh consumo*')]:
        if val is not None:
            parts.append(f'• {_v(val,2)} {unit}')
    if f['daily_load_delta'] is not None:
        sign='+' if f['daily_load_delta']>=0 else ''
        parts.append(f'• Consumo a la misma hora: {sign}{f["daily_load_delta"]}% frente a mediana histórica.')
    elif f['aligned_days']['load_today_kwh']<3:
        parts.append('• Todavía no hay tres días con contadores comparables a esta misma hora.')
    if f['soc'] is not None and f['soc']<95:
        parts.append(f'• Batería {f["soc"]:.0f}%: por debajo de la reserva deseada.')
    if f['coverage_gap']:
        parts.append('⚠️ Hubo huecos de monitorización; el gráfico no representa todas las horas.')
    parts.append('(*Contadores de consumo aún pendientes de validar con SOLARMAN.)')
    return '\n'.join(parts)
