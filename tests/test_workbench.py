import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import workbench as w

class Workbench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "snapshot.json"
    def test_empty(self):
        obj = dict(w.demo(),agents=[],tasks=[])
        w.atomic_write(self.path,obj)
        self.assertEqual(w.read_snapshot(self.path),obj)
    def test_missing(self):
        with self.assertRaises(FileNotFoundError):
            w.read_snapshot(self.path)
    def test_bad_sources(self):
        for patch_ in ({"updated_at":"2026-01-01"},{"tasks":{}},{"agents":[{"name":"A","state":"unknown"}]},{"schema_version":2}):
            with self.subTest(patch_=patch_), self.assertRaises((ValueError,TypeError)):
                w.atomic_write(self.path,dict(w.demo(),**patch_))
                w.read_snapshot(self.path)
    def test_atomic_failure_preserves_previous(self):
        obj=w.demo()
        w.atomic_write(self.path,obj)
        with patch("workbench.os.replace",side_effect=PermissionError),self.assertRaises(PermissionError):
            w.atomic_write(self.path,dict(obj,tasks=[]))
        self.assertEqual(w.read_snapshot(self.path),obj)
        self.assertEqual(list(self.path.parent.iterdir()),[self.path])
    def test_history(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        obj=w.demo()
        self.assertEqual(len(w.observe(db,obj)),1)
        self.assertEqual(len(w.observe(db,obj)),1)
        for i in range(105):
            obj["tasks"][0]["name"]=str(i)
            hist=w.observe(db,obj)
        self.assertEqual(len(hist),100)
    def test_input_limit(self):
        self.path.write_bytes(b" "*(w.LIMIT+1))
        with self.assertRaises(ValueError):
            w.read_snapshot(self.path)
    def test_plan_distinguishes_recommendation(self):
        obj={"schema":"piya-workbench/plan-v1","tasks":[{"name":"A","state":"ready","model":"proposal"}]}
        w.atomic_write(self.path,obj)
        row=w.extra_rows(self.path,"plan")[0]
        self.assertIsNone(row["model"])
        self.assertEqual(row["label"],"ready")
    def test_events_as_data(self):
        w.atomic_write(self.path,[{"kind":"start","worker":"demo","evidence":"example only"}])
        self.assertEqual(w.extra_rows(self.path,"events")[0]["summary"],"example only")
    def test_clock_and_unknown(self):
        from datetime import timedelta,datetime,timezone
        t=datetime.now(timezone.utc)
        runtime={"observed_at":t.isoformat(),"valid_seconds":90,"known":True}
        self.assertTrue(w.plan_is_fresh(runtime,t))
        self.assertFalse(w.plan_is_fresh(runtime,t+timedelta(seconds=91)))
        self.assertFalse(w.plan_is_fresh(dict(runtime,known=False),t))
    def test_plan_recent_is_newest_first(self):
        w.atomic_write(self.path,{"schema":"piya-workbench/plan-v1","recent_events":[{"kind":"progress","summary":"new"},{"kind":"start","summary":"old"}]})
        self.assertEqual([r["summary"] for r in w.extra_rows(self.path,"events")],["new","old"])
