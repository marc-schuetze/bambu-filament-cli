import tempfile
import unittest
from pathlib import Path

from bambu_cli import api, cli, mqtt


class Credentials(unittest.TestCase):
    def test_save_env_merges_keys_and_sets_mode_600(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("# comment\nBAMBU_ACCOUNT=a@b\n")
            api.save_env({"BAMBU_TOKEN": "x=y"}, p)
            self.assertEqual(api.load_env(p), {"BAMBU_ACCOUNT": "a@b", "BAMBU_TOKEN": "x=y"})
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)


class Records(unittest.TestCase):
    SETTING = {"filamentVendor": "Bambu Lab", "filamentType": "PETG", "filamentName": "PETG Translucent",
               "filamentId": "GFG01", "isSupport": False}

    def test_spool_body_keeps_alpha_only_for_transparent(self):
        clear = api.spool_body({"fila_color": ["#00000000"]}, self.SETTING)
        black = api.spool_body({"fila_color": ["#000000ff"]}, self.SETTING, note="n")
        self.assertEqual(clear["color"], "#00000000")
        self.assertEqual(black["color"], "#000000")
        self.assertEqual((black["createType"], black["netWeight"], black["note"]), ("manual", 1000, "n"))

    def test_normalize_color(self):
        self.assertEqual(api.normalize_color("#ffffffff"), "#FFFFFF")
        self.assertEqual(api.normalize_color("#00000000"), "#00000000")

    def test_task_usage_scales_aborted_jobs(self):
        mapping = [{"filamentId": "GFA00", "sourceColor": "FFFFFFFF", "weight": 100}]
        done = {"status": 2, "amsDetailMapping": mapping}
        aborted = {"status": 3, "costTime": 3600, "startTime": "2026-12-30T07:00:00Z",
                   "endTime": "2026-12-30T07:30:00Z", "amsDetailMapping": mapping}
        self.assertEqual(list(api.task_usage(done)), [("GFA00", "#FFFFFF", 100.0)])
        self.assertAlmostEqual(list(api.task_usage(aborted))[0][2], 50.0)


class Helpers(unittest.TestCase):
    def spool(self, id, rfid="", created=0, note="", net=1000, color="#000000"):
        return {"id": id, "RFID": rfid, "createdAt": created, "note": note, "filamentId": "GFA00",
                "color": color, "netWeight": net, "totalNetWeight": 1000}

    def test_twins_only_when_manual_entry_is_older(self):
        old_rfid = self.spool(1, rfid="AB" * 16, created=10)
        manual = self.spool(2, created=20)
        self.assertEqual(api.find_twins([old_rfid, manual]), [])
        new_rfid = self.spool(3, rfid="CD" * 16, created=30)
        self.assertEqual([(r["id"], m["id"]) for r, m in api.find_twins([old_rfid, manual, new_rfid])], [(3, 2)])

    def test_twins_skip_used_and_other_colours(self):
        manual = self.spool(2, created=5, net=400)
        other = self.spool(4, created=5, color="#FFFFFF")
        rfid = self.spool(3, rfid="CD" * 16, created=30)
        self.assertEqual(api.find_twins([manual, other, rfid]), [])

    def test_slot_label(self):
        self.assertEqual(api.slot_label({"inPrinter": True, "amsId": 0, "slotId": "2"}), "A3")
        self.assertEqual(api.slot_label({"inPrinter": True, "amsId": 255, "slotId": "0"}), "ext")
        self.assertEqual(api.slot_label({"inPrinter": False}), "")

    def test_task_progress(self):
        t = {"startTime": "2026-12-30T10:00:00Z", "costTime": 7200}
        done, left = api.task_progress(t, now=api._ts("2026-12-30T11:00:00Z"))
        self.assertEqual((round(done, 2), int(left)), (0.5, 3600))


class Usage(unittest.TestCase):
    def job(self, id, tray, grams, color="FFFFFFFF", fid="GFA00", status=2):
        return {"id": id, "status": status, "startTime": f"2026-12-2{id}T10:00:00Z", "endTime": None,
                "costTime": 3600, "deviceId": "DEV",
                "amsDetailMapping": [{"ams": tray, "filamentId": fid, "targetColor": color, "weight": grams}]}

    def spool(self, id, net=1000, rfid="", tray=None, color="#FFFFFF"):
        s = {"id": id, "RFID": rfid, "netWeight": net, "totalNetWeight": 1000, "filamentId": "GFA00",
             "color": color, "createdAt": 0, "inPrinter": tray is not None, "devId": "DEV"}
        if tray is not None:
            s.update(amsId=tray // 4, slotId=str(tray % 4))
        return s

    def test_rfid_tray_skipped_manual_tray_booked(self):
        spools = [self.spool(1, rfid="AB" * 16, tray=1), self.spool(2, tray=0)]
        rows, weights = api.plan_usage([self.job(1, 1, 50), self.job(2, 0, 30)], spools, set(), 0)
        self.assertEqual([r["spool"] and r["spool"]["id"] for r in rows], [None, 2])
        self.assertEqual(weights, {2: 970})

    def test_opened_spool_preferred_then_reused(self):
        spools = [self.spool(5), self.spool(6, net=400)]
        rows, weights = api.plan_usage([self.job(1, 255, 100), self.job(2, 255, 50)], spools, set(), 0)
        self.assertEqual(weights, {6: 250})

    def test_full_spools_take_oldest_and_done_jobs_skipped(self):
        spools = [self.spool(9), self.spool(7)]
        rows, weights = api.plan_usage([self.job(1, 255, 100), self.job(2, 255, 10)], spools, {"2"}, 0)
        self.assertEqual(weights, {7: 900})

    def test_two_opened_spools_are_ambiguous(self):
        spools = [self.spool(1, net=500), self.spool(2, net=600)]
        rows, weights = api.plan_usage([self.job(1, 255, 10)], spools, set(), 0)
        self.assertEqual((weights, rows[0]["reason"][:9]), ({}, "ambiguous"))

    def test_tray_label(self):
        self.assertEqual([api.tray_label(t) for t in (0, 3, 5, 255)], ["A1", "A4", "B2", "ext"])


class Mqtt(unittest.TestCase):
    def test_remaining_length_encoding(self):
        self.assertEqual(mqtt._packet(0x30, b"x" * 200)[:3], bytes([0x30, 0xC8, 0x01]))

    def test_merge_keeps_nested_fields(self):
        state = {"ams": {"temp": "30", "humidity": "2"}}
        mqtt.merge(state, {"ams": {"temp": "31"}, "mc_percent": 5})
        self.assertEqual(state, {"ams": {"temp": "31", "humidity": "2"}, "mc_percent": 5})


class Parser(unittest.TestCase):
    def test_json_flag_before_and_after_command(self):
        p = cli.build_parser()
        self.assertTrue(p.parse_args(["--json", "spools"]).json)
        self.assertTrue(p.parse_args(["spools", "--json"]).json)
        self.assertFalse(getattr(p.parse_args(["spools"]), "json", False))

    def test_add_defaults(self):
        a = cli.build_parser().parse_args(["add", "10100"])
        self.assertEqual((a.qty, a.weight, a.dry_run), (1, 1000, False))


if __name__ == "__main__":
    unittest.main()
