"""Contexto y valoraciones basadas en evidencias para el asesor de energía.

No cambia registros, nunca escribe al inversor y no requiere librerías adicionales.
Los datos de histórico se leen únicamente de SQLite local.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

from solar_core import daily_records, recent_samples, summary


def informe_contexto(db, cfg: dict, last: dict) -> dict:
    ts = int(last['ts'])
    ahora = datetime.fromtimestamp(ts)
    hoy = ahora.date()
    muestra_dia = summary(db, hoy.isoformat())
    ultimas_24h = recent_samples(db, ts - 86400)
    ultimas_24h = [r for r in ultimas_24h if r['ts'] <= ts]

    # No comparar con otros días a menos que tengan una cantidad razonable de datos
    # y lleguen hasta el final de la tarde; el mapa no tiene corrección por clima.
    anteriores = []
    consumos_misma_hora = []
    dias_comparables = set()
    for i in range(1, 8):
        d = hoy - timedelta(days=i)
        rows = daily_records(db, d.isoformat())
        if not rows:
            continue
        for r in rows:
            tm = datetime.fromtimestamp(r['ts'])
            if tm.hour == ahora.hour and r.get('load_w') is not None:
                consumos_misma_hora.append(float(r['load_w']))
                dias_comparables.add(d.isoformat())
        if len(rows) >= 30 and datetime.fromtimestamp(rows[-1]['ts']).hour >= 19:
            registro = summary(db, d.isoformat())
            if registro.get('pv_today_kwh') is not None:
                anteriores.append({'fecha': d.isoformat(), 'solar_kwh': registro['pv_today_kwh']})

    anteriores = anteriores[:7]
    actual = {k:last.get(k) for k in (
        'state', 'grid_hz', 'grid_v', 'grid_signed_w', 'pv_total_w',
        'battery_soc', 'battery_w', 'load_w')}
    potencia_red = last.get('grid_signed_w')
    actual['importacion_red_w'] = (potencia_red * cfg.get('grid_signed_import_multiplier', -1)
                                  if potencia_red is not None else None)
    actual.pop('grid_signed_w', None)

    historico_24h = {
        'muestras': len(ultimas_24h),
        'max_consumo_w': max((r['load_w'] for r in ultimas_24h if r.get('load_w') is not None), default=None),
        'max_solar_w': max((r['pv_total_w'] for r in ultimas_24h if r.get('pv_total_w') is not None), default=None),
        'min_soc_pct': min((r['battery_soc'] for r in ultimas_24h if r.get('battery_soc') is not None), default=None),
        'max_soc_pct': max((r['battery_soc'] for r in ultimas_24h if r.get('battery_soc') is not None), default=None),
    }
    # Una mediana histórica en la misma hora solo tiene sentido con varios días.
    mediana_hora = (round(median(consumos_misma_hora), 0)
                    if len(dias_comparables) >= 3 and len(consumos_misma_hora) >= 12 else None)
    produccion_media = (round(sum(d['solar_kwh'] for d in anteriores) / len(anteriores), 2)
                       if len(anteriores) >= 3 else None)

    return {
        'hora_local_lectura': ahora.strftime('%Y-%m-%d %H:%M'),
        'hora_del_dia': ahora.hour,
        'actual': actual,
        'hoy_contadores_modbus': {
            k: muestra_dia.get(k) for k in ('pv_today_kwh','load_today_kwh',
                                            'import_today_kwh','export_today_kwh')},
        'muestras_hoy': muestra_dia['readings'],
        'ultimas_24h': historico_24h,
        'comparacion': {
            'consumo_mediano_misma_hora_7_dias_w': mediana_hora,
            'dias_distintos_con_consumo_comparable': len(dias_comparables),
            'produccion_diaria_media_dias_completos_kwh': produccion_media,
            'dias_con_produccion_para_comparar': len(anteriores),
        },
        'preferencia_del_propietario': (
            'Desea usar la batería como respaldo, idealmente cargada al 100%; '
            'no se ha confirmado que el inversor esté configurado así.'),
        'fiabilidad': (
            'Producción diaria y SOC contrastados anteriormente. '
            'Contadores de consumo/importación/exportación pendientes de validación; '
            'no inferir autosuficiencia ni ahorro económico hasta verificarlos. '
            'Sin datos de irradiación ni meteorología comparada.'),
        'rangos_de_alerta_configurados': {
            'tension_v': [cfg.get('grid_voltage_min', 207), cfg.get('grid_voltage_max', 253)],
            'frecuencia_hz': [cfg.get('grid_frequency_min', 49), cfg.get('grid_frequency_max', 51)],
            'soc_bajo_pct': cfg.get('battery_soc_low_pct', 15),
        },
    }


def valoracion_verificable(c: dict) -> str:
    """Da utilidad inmediata aun si Qwen tarda o no responde."""
    a = c['actual']; refs = c['comparacion']; hoy = c['hoy_contadores_modbus']
    msg = []
    load = a.get('load_w')
    base = refs.get('consumo_mediano_misma_hora_7_dias_w')
    if load is not None:
        if base and base > 0:
            pct = 100 * (load - base) / base
            etiqueta = 'por encima' if pct > 0 else 'por debajo'
            msg.append(f'**Consumo:** {load:.0f} W, un {abs(pct):.0f} % {etiqueta} de la mediana de la misma hora en al menos tres días anteriores ({base:.0f} W). Es una comparación orientativa.')
        else:
            msg.append(f'**Consumo:** {load:.0f} W ahora. Aún no hay suficientes días a la misma hora para afirmar si es elevado o normal en esta vivienda.')
    pv = a.get('pv_total_w')
    if pv is not None:
        noche_segura = c['hora_del_dia'] >= 21 or c['hora_del_dia'] < 6
        if pv == 0 and noche_segura:
            msg.append('**Solar:** 0 W en horario nocturno; es esperable y no indica una avería.')
        elif pv == 0:
            msg.append('**Solar:** 0 W en esta medición; por sí solo no permite diagnosticar un fallo sin irradiación, hora y otras lecturas.')
        else:
            msg.append(f'**Solar:** las placas están aportando {pv:.0f} W en este momento.')
    pvh = hoy.get('pv_today_kwh')
    if pvh is not None:
        avg = refs.get('produccion_diaria_media_dias_completos_kwh')
        if avg is not None and c['hora_del_dia'] >= 21:
            dif = 100 * (pvh-avg)/avg if avg else None
            if dif is not None:
                msg.append(f'**Balance solar del día:** {pvh:.2f} kWh; {abs(dif):.0f} % '+('por encima' if dif>=0 else 'por debajo')+f' de la media disponible de {refs["dias_con_produccion_para_comparar"]} días completos. Sin meteorología, esa diferencia no demuestra un problema.')
        else:
            msg.append(f'**Producción acumulada hoy:** {pvh:.2f} kWh. Aún no hay una comparativa fiable con días completos y meteorología.')
    soc = a.get('battery_soc')
    if soc is not None:
        if soc < 100:
            nivel = 'baja' if soc < 30 else 'parcial' if soc < 70 else 'elevada, aunque no completa'
            msg.append(f'**Batería:** {soc:.0f} %, una reserva {nivel}. Está por debajo del objetivo deseado de mantenerla llena para cortes de red; no demuestra una avería ni confirma qué modo está configurado.')
        else:
            msg.append('**Batería:** 100 % de carga indicada, favorable para disponer de reserva ante un corte; la autonomía real depende del consumo y la capacidad útil.')
    v = a.get('grid_v'); hz = a.get('grid_hz')
    vlim = c['rangos_de_alerta_configurados']['tension_v']; flim = c['rangos_de_alerta_configurados']['frecuencia_hz']
    if v is not None and hz is not None:
        dentro = vlim[0] <= v <= vlim[1] and flim[0] <= hz <= flim[1]
        msg.append(f'**Red eléctrica:** {v:.1f} V y {hz:.2f} Hz, '+('dentro' if dentro else 'fuera')+' de los rangos de aviso configurados. Estas medidas no sustituyen una comprobación eléctrica.')
    return '\n\n'.join(msg)
