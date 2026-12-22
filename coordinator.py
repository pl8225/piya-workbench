"""Portable recommendation/receipt engine. No network, no credentials, no agent API."""
import argparse
import collections
import datetime as dt
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
import tempfile

SCHEMA = "piya-workbench/plan-v1"
MAX_WORKERS = 6
FRESH_SECONDS = 90

def require(ok, why):
    if not ok:
        raise ValueError(why)

def string(s):
    return isinstance(s, str) and bool(s.strip())

def canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def now():
    return dt.datetime.now(dt.timezone.utc)

def stamp(s):
    d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    require(d.tzinfo is not None, "timestamp needs timezone")
    return d

def strings(xs):
    return isinstance(xs, list) and all(map(string, xs)) and len(xs) == len(set(xs))

def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, spec TEXT NOT NULL, state TEXT NOT NULL,
                                     worker TEXT, evidence TEXT, latest TEXT);
    CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, body TEXT NOT NULL, at TEXT NOT NULL);
    """)

def rows(db):
    return {i:dict(json.loads(spec), state=state, worker=worker, evidence=evidence, latest=latest)
            for i,spec,state,worker,evidence,latest in db.execute("SELECT * FROM tasks ORDER BY id")}

def add(db, specs):
    require(isinstance(specs, list), "tasks must be an array")
    current=rows(db)
    known=set(current)
    incoming=set()
    for t in specs:
        require(isinstance(t,dict) and all(string(t.get(k)) for k in ("id","name","model","effort","accept")), "task must declare id/name/model/effort/accept")
        require(set(t) <= {"id","name","model","effort","accept","priority","deps","locks","approval","gate"}, "unknown task key")
        require(t["id"] not in incoming,"duplicate task id")
        incoming.add(t["id"])
        require(type(t.get("priority")) is int and 0<=t["priority"]<=9, "priority 0..9")
        require(t.get("approval") in ("granted","required"), "explicit approval required")
        require(t.get("gate","standard") in ("standard","manual","device"), "unknown acceptance gate")
        for k in ("deps","locks"):
            require(strings(t.get(k)), k+" must be a unique string array")
        if t["id"] in known:
            require(db.execute("SELECT spec FROM tasks WHERE id=?",(t["id"],)).fetchone()[0]==canon(t),"existing id has different spec; use new revision id")
        current[t["id"]]=t
    visiting=set(); seen=set()
    def visit(k):
        require(k in current,"unknown dependency: "+k)
        require(k not in visiting,"cycle: "+k)
        if k in seen: return
        visiting.add(k)
        for d in current[k]["deps"]: visit(d)
        visiting.remove(k); seen.add(k)
    for k in current: visit(k)
    for t in specs:
        db.execute("INSERT OR IGNORE INTO tasks VALUES (?,?,?,NULL,NULL,NULL)",(t["id"],canon(t),"ready" if t["approval"]=="granted" else "permission"))

def public_label(value):
    """Best-effort minimization; do not submit secrets or raw command lines."""
    if value is None: return None
    require(string(value) and len(value)<=240 and not any(ord(x)<32 for x in value), "use a short single-line public summary")
    if re.search(r"(?i)https?://|(?<!\w)[a-z]:[\\/]|\\\\[^\s]+|/(?:home|users|tmp)/|(?:token|password|secret|authorization|api[_-]?key)\s*[:=]|\b(?:gh[pousr]_|github_pat_|sk-[a-z0-9_-]{8})|-----BEGIN [A-Z ]*PRIVATE KEY",value):
        return "[private reference omitted]"
    return value

def record(db,e):
    require(isinstance(e,dict) and all(string(e.get(k)) for k in ("id","task","kind","evidence")), "event needs id/task/kind/evidence")
    require(set(e) <= {"id","task","kind","evidence","worker","actual_model","actual_effort","gate","action","summary"}, "unknown event key")
    for item in ("action","summary","evidence","worker","actual_model","actual_effort"):
        if item in e:
            require(public_label(e[item]) == e[item], "remove private details: use a short opaque receipt or summary")
    existing=db.execute("SELECT body FROM events WHERE id=?",(e["id"],)).fetchone()
    if existing:
        require(existing[0]==canon(e),"event id reused with different content")
        return "duplicate"
    all_t=rows(db); t=all_t.get(e["task"]); require(t is not None,"unknown task")
    k=e["kind"]; s=t["state"]; w=t["worker"]
    allowed={"authorize":({"permission"},"ready"),"start":({"ready"},"running"),"deliver":({"running"},"review"),"progress":({"running"},"running"),
             "verify":({"review"},"verified"),"block":({"ready","running","review"},"blocked"),
             "retry":({"blocked","review"},"ready")}
    require(k in allowed and s in allowed[k][0],f"invalid transition: {s} -> {k}")
    when=now().isoformat()
    if k=="start":
        w=e.get("worker"); require(string(w),"actual worker receipt required")
        require(all(all_t[d]["state"]=="verified" for d in t["deps"]), "dependency not verified")
        for a in all_t.values():
            if a["state"]=="running":
                require(a["worker"]!=w,"worker already assigned")
                require(not set(a["locks"]).intersection(t["locks"]),"resource locked")
        require(sum(a["state"]=="running" for a in all_t.values())<MAX_WORKERS, "capacity exhausted")
    if k=="progress": require(e.get("worker")==w and string(w) and string(e.get("action")),"progress needs assigned worker and action")
    if k=="verify":
        require(e.get("gate")==t.get("gate","standard"),"verification must cover declared gate")
    db.execute("INSERT INTO events VALUES(?,?,?)",(e["id"],canon(e),when))
    db.execute("UPDATE tasks SET state=?,worker=?,evidence=?,latest=? WHERE id=?",
               (allowed[k][1], w if k in {"start","progress","deliver","verify"} else None,e["evidence"],when,t["id"]))
    return "recorded"

def live_snapshot(raw, clock):
    if raw is None: return None,"no runtime snapshot"
    try:
        require(raw.get("source")=="runtime" and raw.get("complete") is True,"not a complete runtime snapshot")
        age=(clock-stamp(raw["at"])).total_seconds()
        require(-5<=age<=FRESH_SECONDS,"expired runtime snapshot")
        cap=raw["capacity"]
        require(type(cap) is int and 0<=cap<=MAX_WORKERS,"invalid worker capacity")
        workers=raw["workers"]; require(isinstance(workers,list),"workers must be an array")
        require(all(isinstance(w,dict) and string(w.get("id")) and strings(w.get("locks")) and
                    (w.get("task") is None or string(w["task"])) for w in workers),"unknown worker locks/identity")
        require(len({w["id"] for w in workers})==len(workers),"duplicate worker id")
        tasks=[w["task"] for w in workers if w.get("task")]
        require(len(tasks)==len(set(tasks)),"duplicate live assignment")
        models=raw["models"]
        require(isinstance(models,dict) and all(string(k) and strings(v) for k,v in models.items()),"invalid model capabilities")
        return raw,None
    except (KeyError,ValueError,TypeError,AttributeError) as ex:
        return None,str(ex)

def plan(db, raw=None, dashboard=None, clock=None):
    clock=clock or now()
    live,why=live_snapshot(raw,clock)
    all_t=rows(db)
    running={t["worker"]:t for t in all_t.values() if t["state"]=="running"}
    locks={lock for t in running.values() for lock in t["locks"]}
    live_tasks=set(); receipts={}; worker_ids=set()
    if live is not None:
        for w in live["workers"]:
            worker_ids.add(w["id"])
            if w.get("task"):
                live_tasks.add(w["task"])
                if w["task"] in all_t: locks.update(all_t[w["task"]]["locks"])
            locks.update(w["locks"])
        # If a worker disappeared or was repurposed, keep its reservation until reconciled.
        missing=sorted(set(running)-worker_ids)
        mismatched=[w["id"] for w in live["workers"] if w["id"] in running and w.get("task") not in (None,running[w["id"]]["id"])]
        if missing or mismatched:
            why="reconcile missing/changed worker receipt: "+", ".join(missing+mismatched)
    capacity=live["capacity"] if live else None
    slots=max(0,capacity-len(worker_ids)) if live and not why else 0
    start_slots=slots
    for (body,) in db.execute("SELECT body FROM events ORDER BY rowid"):
        e=json.loads(body)
        if e["kind"]=="start": receipts[e["task"]]=e
    last=db.execute("SELECT at FROM events WHERE json_extract(body,'$.kind')='start' ORDER BY rowid DESC LIMIT 1").fetchone()
    tasks=[]; batch=[]; counts=collections.Counter()
    for t in sorted(all_t.values(),key=lambda x:(x["priority"],x["id"])):
        s=t["state"]; reason=None; status=s
        if s=="ready":
            pending=[d for d in t["deps"] if all_t[d]["state"]!="verified"]
            if pending: status,reason="dependency",", ".join(pending)
            elif why: status,reason="unknown_runtime",why
            elif t["id"] in live_tasks: status,reason="live_unrecorded","reconcile actual start"
            elif t["effort"] not in live["models"].get(t["model"],[]): status,reason="model_unavailable","required model/effort unavailable"
            elif locks.intersection(t["locks"]): status,reason="resource_busy",", ".join(sorted(locks.intersection(t["locks"])))
            elif not slots: status="capacity"
            else:
                status="recommended"; batch.append(t["id"]); locks.update(t["locks"]); slots-=1
        elif s=="review":
            status={"manual":"awaiting_user","device":"awaiting_device","standard":"awaiting_verification"}[t.get("gate","standard")]
        elif s=="running" and (not live or t["worker"] not in worker_ids): status="running_unconfirmed"
        receipt=receipts.get(t["id"],{}) if s in ("running","review","verified") else {}
        tasks.append(dict(id=t["id"],name=t["name"],priority=t["priority"],state=status,recorded_state=s,
                          reason=reason,model=t["model"],effort=t["effort"],actual_model=receipt.get("actual_model"),
                          actual_effort=receipt.get("actual_effort"),worker=t["worker"],evidence=t["evidence"],accept=t["accept"],gate=t.get("gate","standard")))
        counts[status]+=1
    recent=[]
    for body,at in db.execute("SELECT body,at FROM events ORDER BY rowid DESC LIMIT 20"):
        e=json.loads(body)
        values={}
        for key in ("worker","action","summary","evidence","task"):
            try: values[key]=public_label(e.get(key))
            except ValueError: values[key]="[private reference omitted]"
        recent.append(dict(kind=e["kind"],at=at,**values))
    return dict(recent_events=recent,schema=SCHEMA,runtime=dict(known=live is not None and not why,reason=why,
                observed_at=raw.get("at") if isinstance(raw,dict) else None,valid_seconds=FRESH_SECONDS,
                capacity=capacity,active=len(worker_ids) if live else None,free_before_plan=start_slots if not why else None),
                last_dispatch_at=last[0] if last else None, batch=batch,counts=dict(counts),tasks=tasks,
                dashboard_at=dashboard.get("updated_at") if isinstance(dashboard,dict) else None)

def load(path):
    return json.loads(sys.stdin.read() if path=="-" else Path(path).read_text(encoding="utf-8-sig"))

def write_atomic(path, obj):
    p=Path(path)
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=p.parent,prefix=p.name+".",delete=False) as f:
        tmp=Path(f.name)
        try: f.write(canon(obj)+"\n"); f.flush(); os.fsync(f.fileno())
        except BaseException: f.close(); tmp.unlink(missing_ok=True); raise
    try: os.replace(tmp,p)
    finally: tmp.unlink(missing_ok=True)

def main(args=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True,help="private SQLite queue file")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("add").add_argument("tasks",help="JSON list, use - for stdin")
    r=sub.add_parser("record"); r.add_argument("event",help="JSON receipt or -")
    q=sub.add_parser("plan"); q.add_argument("--live"); q.add_argument("--dashboard"); q.add_argument("--out")
    sub.add_parser("history")
    a=p.parse_args(args)
    if a.cmd in ("plan","history"):
        db=sqlite3.connect(Path(a.db).resolve().as_uri()+"?mode=ro",uri=True)
    else:
        db=sqlite3.connect(a.db,timeout=10)
    try:
        if a.cmd in ("add","record"):
            setup(db); db.execute("BEGIN IMMEDIATE")
            if a.cmd=="add": add(db,load(a.tasks)); result={"status":"ok","tasks":len(rows(db))}
            else: result={"status":record(db,load(a.event))}
            db.commit()
        else:
            db.execute("BEGIN")
            if a.cmd=="history": result=[dict(json.loads(b),recorded_at=at) for b,at in db.execute("SELECT body,at FROM events ORDER BY rowid")]
            else:
                result=plan(db,load(a.live) if a.live else None,load(a.dashboard) if a.dashboard else None)
                if a.out:
                    require(Path(a.out).suffix.lower()==".json","plan output must be a separate JSON file")
                    reserved=[a.db,a.live,a.dashboard,__file__]
                    require(all(Path(a.out).resolve()!=Path(s).resolve() for s in reserved if s and s!="-"),"output would overwrite an input")
                    write_atomic(a.out,result)
        print(json.dumps(result,ensure_ascii=True));return 0
    finally: db.close()

if __name__=="__main__":
    try: sys.exit(main())
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as e:
        print("coordinator: "+str(e),file=sys.stderr); sys.exit(2)
