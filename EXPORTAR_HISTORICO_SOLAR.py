"""Exporta datos reales a CSV ZIP, sin claves Telegram, configuración ni registros Modbus nuevos.

Lee SQLite en modo solo lectura; seguro mientras monitor.py sigue registrando datos.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
DB = BASE / 'datos' / 'solar.db'


def csv_bytes(fields, rows):
    stream = io.StringIO(newline='')
    w = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return stream.getvalue().encode('utf-8-sig')


def export(db_path: Path = DB, dest: Path | None = None):
    if not db_path.is_file():
        raise RuntimeError('No existe base de datos: '+str(db_path))
    db = sqlite3.connect('file:'+db_path.resolve().as_posix()+'?mode=ro', uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        source = [dict(x) for x in db.execute('SELECT * FROM samples ORDER BY ts, id')]
        events = [dict(x) for x in db.execute('SELECT * FROM events ORDER BY ts,id')]
    finally:
        db.close()
    if not source:
        raise RuntimeError('La base de datos todavía no contiene mediciones.')
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    dest = dest or (BASE/'exportaciones'/f'Historico_SOLAR_{stamp}.zip')
    dest.parent.mkdir(parents=True, exist_ok=True)
    readings = []
    byday = defaultdict(list)
    for r in source:
        r['fecha_hora_local'] = datetime.fromtimestamp(r['ts']).strftime('%Y-%m-%d %H:%M:%S')
        byday[r['fecha_hora_local'][:10]].append(r)
        readings.append(r)
    summaries, gaps = [], []
    for day, rows in sorted(byday.items()):
        def last(field):
            return next((r[field] for r in reversed(rows) if r.get(field) is not None), None)
        max_load = max((r['load_w'] for r in rows if r['load_w'] is not None), default=None)
        soc = last('battery_soc')
        gaps_today = []
        for a,b in zip(rows, rows[1:]):
            seconds = b['ts'] - a['ts']
            if seconds > 600:
                rec = {'fecha': day,'desde':a['fecha_hora_local'], 'hasta':b['fecha_hora_local'],
                       'minutos':round(seconds/60,1)}
                gaps.append(rec)
                gaps_today.append(rec)
        midnight = datetime.fromtimestamp(rows[0]['ts']).replace(hour=0,minute=0,second=0,microsecond=0)
        expected = int((rows[-1]['ts']-midnight.timestamp())/120)+1
        summaries.append({
            'fecha': day, 'lecturas': len(rows), 'primera_lectura':rows[0]['fecha_hora_local'],
            'ultima_lectura':rows[-1]['fecha_hora_local'], 'cobertura_aprox_pct':
                round(min(100.0,len(rows)/max(1,expected)*100),1),
            'produccion_fv_kwh': last('pv_today_kwh'),
            'consumo_kwh':last('load_today_kwh'),
            'red_importada_kwh':last('import_today_kwh'),
            'red_exportada_kwh':last('export_today_kwh'),
            'soc_bateria_ultimo_pct':soc,
            'consumo_maximo_observado_w':max_load,
            'huecos_mas_10min':len(gaps_today),
        })
    for e in events:
        e['fecha_hora_local'] = datetime.fromtimestamp(e['ts']).strftime('%Y-%m-%d %H:%M:%S')
    info = {
        'origen':'Monitor Solar IA - base SQLite local, no son datos descargados de SOLARMAN Cloud',
        'creado_en':datetime.now().isoformat(timespec='seconds'),
        'lecturas_totales':len(readings), 'dias':len(summaries),
        'nota':'La cobertura se calcula con 120s estimados; las curvas NO deben unir huecos largos.',
        'nota_energia':'Contadores extraídos de registros Modbus; contrastar consumo/importación a la misma hora con SOLARMAN.',
        'seguridad':'No se exportan .env, token Telegram, ID de grupo, credenciales ni configuración.',
    }
    with zipfile.ZipFile(dest, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('lecturas_reales.csv', csv_bytes(['fecha_hora_local']+[k for k in readings[0] if k!='fecha_hora_local'],readings))
        z.writestr('resumen_por_dia.csv', csv_bytes(list(summaries[0]),summaries))
        z.writestr('huecos_de_lectura.csv', csv_bytes(['fecha','desde','hasta','minutos'],gaps))
        z.writestr('incidencias.csv', csv_bytes(['fecha_hora_local'] + [k for k in (events[0] if events else {'id':None,'ts':None,'kind':None,'level':None,'message':None,'is_recovery':None}) if k!='fecha_hora_local'],events))
        z.writestr('NOTAS.json', json.dumps(info,ensure_ascii=False,indent=2).encode('utf-8'))
    print('HISTÓRICO EXPORTADO:',dest)
    print('Lecturas:',len(readings),'| Días:',len(summaries),'| Huecos >10min:',len(gaps))
    print('Puedes compartir este ZIP para analizar el histórico. No incluye credenciales.')
    return dest


if __name__=='__main__':
    export()
