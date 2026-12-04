"""Pruebas offline sintéticas; no lee SOFAR ni Telegram."""
import importlib
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asesor_energetico_v14 import analizar, generar_informe, lineas_informe, resumen_diario_para_telegram


class SolarV14Tests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.row_factory=sqlite3.Row
        self.db.execute('create table events (ts INTEGER,is_recovery INTEGER)')
        self.db.execute('create table samples (ts INTEGER,load_w REAL,pv_total_w REAL,battery_soc REAL,battery_w REAL,grid_signed_w REAL, pv_today_kwh REAL,load_today_kwh REAL,import_today_kwh REAL,export_today_kwh REAL)')
        self.when=datetime(2026,12,2,14,0)
        self.cfg={'poll_seconds':120,'ai_enabled':False}
        for back in (1,2,3,4):
            day=self.when-timedelta(days=back)
            for i in range(720):
                stamp=day.replace(hour=0,minute=0,second=0)+timedelta(minutes=2*i)
                hour=(i*2)/60
                pv= max(0, 3.8*(1-abs(hour-13)/6)) if 7<=hour<=19 else 0
                self.db.execute('insert into samples values (?,?,?,?,?,?,?,?,?,?)',(
                    int(stamp.timestamp()),200,pv*100,25,0,-200,round(pv,2),round(hour*0.40,2),round(hour*0.3,2),0))
        day=self.when
        for i in range(421):
            stamp=day.replace(hour=0,minute=0,second=0)+timedelta(minutes=2*i)
            hour=(i*2)/60
            self.db.execute('insert into samples values (?,?,?,?,?,?,?,?,?,?)',(
                int(stamp.timestamp()),320,500,25,0,-280,3.8,round(hour*0.6,2),round(hour*0.5,2),0))
        self.db.commit()
        self.last=dict(self.db.execute('select * from samples order by ts desc limit 1').fetchone())

    def tearDown(self): self.db.close()

    def test_consumo_compara_mismo_horario(self):
        f=analizar(self.db,self.cfg,self.last, now=self.last['ts'])
        self.assertGreaterEqual(f['aligned_days']['load_today_kwh'],3)
        self.assertIsNotNone(f['daily_load_delta'])
        self.assertGreater(f['daily_load_delta'],0)
        self.assertEqual(f['soc'],25)
        text=lineas_informe(f)
        self.assertIn('ENERGÍA ACUMULADA HOY',text)
        self.assertIn('COMPARACIÓN CON DÍAS ANTERIORES',text)
        self.assertIn('4.20',text) # 14h x .3 kWh importe de red
        self.assertNotIn('en proceso de carga',text)

    def test_ia_apagada_informe_sigue_funcionando(self):
        f, text, notes=generar_informe(self.db,self.cfg,self.last)
        self.assertIn('RECOMENDACIONES PRIORITARIAS',notes)
        self.assertIn('Qwen desactivado',notes)
        self.assertIn('Batería: 25%',text)

    def test_sin_historial_ni_muestras_completas(self):
        self.db.execute('delete from samples where ts < ?', (int(self.when.replace(hour=0,minute=0).timestamp()),))
        self.db.commit()
        f=analizar(self.db,self.cfg,self.last,now=self.last['ts'])
        self.assertIsNone(f['daily_load_delta'])
        self.assertIn('hacen falta al menos 3',lineas_informe(f))

    def test_summary_sin_qwen(self):
        result=resumen_diario_para_telegram(self.db,self.cfg,self.when.date().isoformat())
        self.assertIn('Valoración energética',result)
        self.assertIn('pendientes de validar',result)

if __name__=='__main__': unittest.main()
