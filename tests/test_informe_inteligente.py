"""Pruebas offline de mejora de informes (sin acceso a inversor ni Ollama)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solar_core import db_connect, store_sample, load_config
from analisis_solar import informe_contexto, valoracion_verificable
from notificaciones import ai_explain


class InformesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = db_connect(Path(self.tmp.name) / 'datos.db')
        self.cfg = json.loads((Path(__file__).resolve().parents[1] / 'config.example.json').read_text(encoding='utf-8'))
        self.cfg['ai_enabled'] = True
        # Horario nocturno en la fecha de prueba: valores de ejemplo.
        self.dt = datetime(2026, 11, 28, 22, 52)
        self.sample = {
            'ts': int(self.dt.timestamp()), 'state':2,
            'grid_hz':50.01, 'grid_v':239.5, 'grid_signed_w':-280,
            'pv1_w':0, 'pv2_w':0, 'pv_total_w':0,
            'battery_soc':25, 'battery_w':0, 'load_w':210,
            'pv_today_kwh':6.3, 'load_today_kwh':None,
            'import_today_kwh':None,'export_today_kwh':None, 'partial_errors':'',
        }
        store_sample(self.db, self.sample)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_sin_historico_no_alucina_comparativas(self):
        ctx = informe_contexto(self.db, self.cfg, self.sample)
        self.assertIsNone(ctx['comparacion']['consumo_mediano_misma_hora_7_dias_w'])
        self.assertIsNone(ctx['comparacion']['produccion_diaria_media_dias_completos_kwh'])
        resp = valoracion_verificable(ctx)
        self.assertIn('210 W', resp)
        self.assertIn('25 %', resp)
        self.assertIn('no hay suficientes días', resp)
        self.assertIn('horario nocturno', resp)

    def test_comparacion_si_3_dias_con_datos(self):
        for n in range(1,4):
            d = self.dt - timedelta(days=n)
            for i in range(35):
                b = dict(self.sample)
                b['ts'] = int(d.replace(hour=22, minute=i % 60).timestamp())
                b['load_w'] = 100.0
                b['pv_today_kwh'] = 8.0
                store_sample(self.db, b)
        ctx = informe_contexto(self.db, self.cfg, self.sample)
        self.assertEqual(ctx['comparacion']['consumo_mediano_misma_hora_7_dias_w'],100)
        self.assertEqual(ctx['comparacion']['produccion_diaria_media_dias_completos_kwh'], 8.0)
        self.assertIn('110 % por encima', valoracion_verificable(ctx))

    def test_peticion_de_qwen_contiene_historico_y_no_envia_claves(self):
        ctx = informe_contexto(self.db, self.cfg, self.sample)
        with patch('notificaciones.requests.post') as post:
            post.return_value.json.return_value = {'response': 'Consumo moderado sin referencia. Batería baja para respaldo.'}
            post.return_value.raise_for_status.return_value = None
            r = ai_explain(self.cfg, 'Informe', self.sample, json.dumps(ctx), style='report')
            self.assertIn('Batería baja',r)
            payload = post.call_args.kwargs['json']
            self.assertIn('comparacion', payload['prompt'])
            self.assertNotIn('logger_serial', payload['prompt'])
            self.assertEqual(payload['options']['num_predict'],480)

if __name__ == '__main__':
    unittest.main()
