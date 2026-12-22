"""Synthetic-only suite, including the CLI and transaction contention."""
import contextlib
import copy
import datetime as dt
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

import coordinator as c

def task(i,p=1,deps=None,locks=None,auth="granted",gate="standard"):
    return dict(id=i,name="Synthetic "+i,model="worker-A",effort="balanced",priority=p,accept="Recorded result for "+i,deps=deps or [],locks=locks or [],approval=auth,gate=gate)
def live(ws=None,cap=6):
    return dict(source="runtime",complete=True,at=c.now().isoformat(),capacity=cap,workers=ws or [],models={"worker-A":["balanced"]})
def event(k,task_id="A",**kw):
    return dict(id=k+task_id,kind=k,task=task_id,evidence="fixture/"+k,**kw)

class Coordinator(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:"); c.setup(self.db)
    def tearDown(self): self.db.close()
    def add(self,*t): c.add(self.db,list(t))
    def plan(self,s=None): return c.plan(self.db,s or live())
    def ev(self,k,i="A",**kw): return c.record(self.db,event(k,i,**kw))
    def test_empty(self):
        self.assertEqual(self.plan()["batch"],[])
    def test_priority_cap_and_named_lock(self):
        self.add(task("Z"),task("A",0,locks=["shared"]),task("B",1,locks=["shared"]),task("Y"))
        r=self.plan(live(cap=2));self.assertEqual(r["batch"],["A","Y"]); self.assertEqual(r["counts"]["resource_busy"],1)
    def test_six_and_external_workers(self):
        self.add(*[task(str(i)) for i in range(8)])
        self.assertEqual(len(self.plan()["batch"]),6)
        self.assertEqual(len(self.plan(live([dict(id="ext",locks=[],task=None)]))["batch"]),5)
        self.assertEqual(self.plan(live(cap=0))["batch"],[])
    def test_models(self):
        self.add(task("A"));l=live();l["models"]={};self.assertEqual(self.plan(l)["counts"],{"model_unavailable":1})
    def test_unknown_and_stale(self):
        self.add(task("A"))
        for l in [None,{},dict(live(),complete=False),dict(live(),source="dashboard"),dict(live(),at="2020-01-01T00:00:00Z"),dict(live(),at="not a date"),dict(live(),workers=[{"id":"x"}]),dict(live(),capacity=7),dict(live(),capacity=True)]:
            with self.subTest(l=l):
                r=c.plan(self.db,l,{"updated_at":"example"});self.assertFalse(r["runtime"]["known"]);self.assertFalse(r["batch"])
    def test_reconcile(self):
        self.add(task("A"),task("B"));self.ev("start",worker="r1")
        self.assertFalse(self.plan()["batch"]); self.assertEqual(self.plan()["counts"]["running_unconfirmed"],1)
        l=live([dict(id="r1",task="A",locks=[])]); self.assertEqual(self.plan(l)["batch"],["B"])
    def test_external_live_task_blocks_dup_and_resources(self):
        self.add(task("A",locks=["X"]),task("B",locks=["X"]),task("C"))
        r=self.plan(live([dict(id="r",task="A",locks=[])]));self.assertEqual(r["batch"],["C"]);self.assertEqual(r["counts"]["live_unrecorded"],1)
    def test_dep_verify_device(self):
        self.add(task("A",gate="device"),task("B",deps=["A"]))
        self.assertEqual(self.plan()["batch"],["A"]);self.ev("start",worker="r");self.ev("deliver")
        self.assertEqual(self.plan()["counts"],{"awaiting_device":1,"dependency":1})
        with self.assertRaises(ValueError): self.ev("verify",gate="standard")
        self.ev("verify",gate="device");self.assertEqual(self.plan()["batch"],["B"])
        self.assertEqual(self.plan()["tasks"][0]["actual_model"],None)
    def test_actual_model_and_time(self):
        self.add(task("A"));self.ev("start",worker="r",actual_model="A-v2",actual_effort="high")
        r=self.plan(live([dict(id="r",task="A",locks=[])]))
        self.assertEqual(r["tasks"][0]["actual_model"],"A-v2");self.assertIsNotNone(r["last_dispatch_at"])
    def test_permissions(self):
        self.add(task("A",auth="required"))
        with self.assertRaises(ValueError): self.ev("start",worker="x")
        self.assertFalse(self.plan()["batch"]);self.ev("authorize");self.assertEqual(self.plan()["batch"],["A"])
    def test_no_double_dispatch(self):
        self.add(task("A",locks=["owns"]),task("B",locks=["owns"]),task("C"))
        self.ev("start",worker="r")
        with self.assertRaises(ValueError): self.ev("start","B",worker="q")
        with self.assertRaises(ValueError): self.ev("start","C",worker="r")
    def test_event_dedup(self):
        self.add(task("A"));self.assertEqual(self.ev("start",worker="r"),"recorded")
        self.assertEqual(self.ev("start",worker="r"),"duplicate")
        with self.assertRaises(ValueError): self.ev("start",worker="no")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0],1)
    def test_graph(self):
        for ts in [[task("A",deps=["A"])],[task("A",deps=["B"])],[task("A",deps=["B"]),task("B",deps=["A"])],[task("A"),task("A")]]:
            with self.assertRaises(ValueError): self.add(*ts)
        self.assertEqual(c.rows(self.db),{})
    def test_existing_tasks_immutable(self):
        self.add(task("A"));self.add(task("A"))
        with self.assertRaises(ValueError): self.add(task("A",p=3))
    def test_failed_deps(self):
        self.add(task("A"),task("B",deps=["A"]));self.ev("block")
        self.assertEqual(self.plan()["counts"],{"blocked":1,"dependency":1})
        with self.assertRaises(ValueError): self.ev("start","B",worker="r")
        self.ev("retry");self.assertEqual(self.plan()["batch"],["A"])
    def test_evidence_required(self):
        self.add(task("A"));self.ev("start",worker="q")
        with self.assertRaises(ValueError): c.record(self.db,{**event("deliver"),"evidence":" "})
    def test_stable_plan(self):
        self.add(task("B"),task("A"));l=live();self.assertEqual(self.plan(l),self.plan(l))
    def test_progress_keeps_worker_and_state(self):
        self.add(task("A"));self.ev("start",worker="w")
        self.ev("progress",worker="w",action="unit tests",summary="4/4 passed")
        l=live([dict(id="w",locks=[],task="A")]);r=self.plan(l)
        self.assertEqual(r["tasks"][0]["state"],"running")
        self.assertEqual(r["recent_events"][0]["summary"],"4/4 passed")
        self.assertEqual(r["recent_events"][0]["worker"],"w")
        self.assertEqual(self.ev("progress",worker="w",action="unit tests",summary="4/4 passed"),"duplicate")
    def test_no_raw_secret_receipt(self):
        self.add(task("A"));self.ev("start",worker="w")
        for bad in ("token=placeholder","C:/Private/fixture.log","https://invalid.test/blob?auth=none","line1\nline2"):
            with self.assertRaises(ValueError):
                c.record(self.db,{**event("progress",worker="w",action="unit tests"),"evidence":bad})
        with self.assertRaises(ValueError): self.ev("progress",worker="other",action="test")
        self.assertEqual(self.plan()["recent_events"][0]["kind"],"start")
    def test_event_log_bounded(self):
        self.add(task("A"));self.ev("start",worker="w")
        for n in range(25):
            c.record(self.db,{**event("progress",worker="w",action="unit tests"),"id":str(n),"summary":str(n)})
        r=self.plan();self.assertEqual(len(r["recent_events"]),20)
        self.assertEqual(r["recent_events"][0]["summary"],"24")
    def test_real_cli_and_concurrent_receipts(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); db=p/"state.sqlite"; queue=p/"queue.json"; queue.write_text(json.dumps([task("A"),task("B",deps=["A"])]))
            lf=p/"live.json";lf.write_text(json.dumps(live()))
            def cmd(*arguments,inp=None):
                return subprocess.run([sys.executable,"-B",c.__file__,"--db",str(db),*map(str,arguments)],input=inp,text=True,capture_output=True,timeout=15)
            self.assertEqual(cmd("add",queue).returncode,0)
            out=p/"view.json";self.assertEqual(cmd("plan","--live",lf,"--out",out).returncode,0); self.assertEqual(json.loads(out.read_text())["batch"],["A"])
            a=json.dumps(event("start",worker="anon"))
            with ThreadPoolExecutor(2) as pool:
                res=list(pool.map(lambda _: cmd("record","-",inp=a),range(2)))
            self.assertEqual(sorted(json.loads(x.stdout)["status"] for x in res),["duplicate","recorded"])
            self.assertEqual(len(json.loads(cmd("history").stdout)),1)
            self.assertNotEqual(cmd("plan","--out",db).returncode,0)
            self.assertEqual(cmd("record","-",inp=json.dumps(event("deliver"))).returncode,0)
            self.assertEqual(cmd("record","-",inp=json.dumps(event("verify",gate="standard"))).returncode,0)
            self.assertEqual(json.loads(cmd("plan","--live",lf).stdout)["batch"],["B"])
            self.assertEqual(len(json.loads(cmd("history").stdout)),3)
if __name__=="__main__": unittest.main()
