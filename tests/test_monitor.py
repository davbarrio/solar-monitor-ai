import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solar_core import (
    combine32, signed16, db_connect, store_sample, latest_sample,
    evaluate, update_alert_state, summary, read_modbus,
)


class SolarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = db_connect(Path(self.tmp.name) / "test.db")
        self.cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.reading = dict(ts=1795908000, state=2, grid_hz=50.02,
                            grid_v=238.1, grid_signed_w=-250,
                            pv1_w=0, pv2_w=0, pv_total_w=0,
                            battery_soc=25, battery_w=0, load_w=240,
                            pv_today_kwh=6.30, load_today_kwh=10.6,
                            import_today_kwh=5.31, export_today_kwh=0,
                            partial_errors="")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_scales_and_sign(self):
        self.assertEqual(signed16(65511), -25)
        self.assertEqual(combine32(0, 630) * 0.01, 6.3)

    def test_sqlite_and_summary(self):
        store_sample(self.db, self.reading)
        self.assertEqual(latest_sample(self.db)["battery_soc"], 25)
        from datetime import datetime
        d = datetime.fromtimestamp(self.reading["ts"]).strftime("%Y-%m-%d")
        ret = summary(self.db, d)
        self.assertEqual(ret["pv_today_kwh"], 6.3)
        self.assertEqual(ret["readings"], 1)

    def test_no_false_night_alert(self):
        self.assertFalse(any(bad for _, bad, _, _ in evaluate(self.db, self.reading, self.cfg)))

    def test_alert_dedup_and_recovery(self):
        for i in range(2):
            self.assertEqual(update_alert_state(self.db, "soc_bajo", True, 3, "warning", "bajo"), [])
        notices = update_alert_state(self.db, "soc_bajo", True, 3, "warning", "bajo")
        self.assertEqual(len(notices), 1)
        self.assertFalse(notices[0]["recovery"])
        self.assertEqual(update_alert_state(self.db, "soc_bajo", True, 3, "warning", "bajo"), [])
        notices = update_alert_state(self.db, "soc_bajo", False, 3, "warning", "bajo")
        self.assertTrue(notices[0]["recovery"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)

    def test_modbus_read_only_and_scale(self):
        class FakeClient:
            def __init__(self, *a, **kw):
                self.reads = {0x0404: [2], 0x0484: [5002], 0x048D: [2381],
                              0x0488: [65511], 0x0586: [0], 0x0589: [0],
                              0x0608: [25], 0x0606: [0], 0x04AF: [24],
                              0x0684: [0, 630], 0x0688: [0, 1060],
                              0x068C: [0, 531], 0x0690: [0, 0]}
            def read_holding_registers(self, register_addr, quantity):
                vals = self.reads[register_addr]
                assert len(vals) == quantity
                return vals
            def disconnect(self):
                pass
            def write_holding_register(self, *args):
                raise AssertionError("Nunca escribir al inversor")
        class FakeModule:
            PySolarmanV5 = FakeClient
        with patch.dict(sys.modules, {"pysolarmanv5": FakeModule()}):
            data = read_modbus(self.cfg, 0)
        self.assertEqual(data["grid_signed_w"], -250)
        self.assertEqual(data["load_w"], 240)
        self.assertEqual(data["grid_hz"], 50.02)
        self.assertEqual(data["pv_today_kwh"], 6.3)
        self.assertEqual(data["battery_soc"], 25)


if __name__ == "__main__":
    unittest.main()
