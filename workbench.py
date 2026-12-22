"""Native, read-only viewer for explicitly reported worker events."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone

LIMIT = 2 * 1024 * 1024
STATES = {"running": "进行中", "waiting": "等待", "blocked": "受阻", "completed": "完成"}
def default_dir():
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_STATE_HOME")
    return Path(base or (Path.home() / ".local" / "state")) / "piya-workbench"

def read_snapshot(path):
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("快照超过 2 MiB")
    obj = json.loads(data.decode("utf-8-sig"))
    if not isinstance(obj, dict) or obj.get("schema_version", 1) != 1:
        raise ValueError("不支持的快照格式")
    stamp = datetime.fromisoformat(obj["updated_at"].replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("更新时间必须含时区")
    for group in ("agents", "tasks"):
        rows = obj[group]
        if not isinstance(rows, list) or len(rows) > 3000:
            raise ValueError("条目格式或数量有误")
        for r in rows:
            if not isinstance(r, dict) or not isinstance(r.get("name"), str) or not r["name"].strip():
                raise ValueError("缺少条目名称")
            if r.get("state") not in STATES:
                raise ValueError("未知条目状态")
            if any(not isinstance(r.get(k, ""), str) for k in ("summary", "model", "effort")):
                raise ValueError("条目文本类型有误")
    return obj

def atomic_write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def observe(db, obj):
    """Keep at most 100 changes; store counts, not task text or prompts."""
    body = json.dumps([obj["agents"], obj["tasks"]], sort_keys=True, ensure_ascii=False)
    key = hashlib.sha256(body.encode()).hexdigest()
    db.execute("CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, stamp TEXT, digest TEXT, agents INTEGER, tasks INTEGER)")
    with db:
        last = db.execute("SELECT digest FROM history ORDER BY id DESC LIMIT 1").fetchone()
        if not last or last[0] != key:
            db.execute("INSERT INTO history(stamp,digest,agents,tasks) VALUES(?,?,?,?)",
                       (obj["updated_at"], key, len(obj["agents"]), len(obj["tasks"])))
            db.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 100)")
    return db.execute("SELECT stamp,agents,tasks FROM history ORDER BY id DESC").fetchall()

def plan_is_fresh(runtime, now=None):
    try:
        if runtime["known"] is not True:
            return False
        stamp = datetime.fromisoformat(runtime["observed_at"].replace("Z", "+00:00"))
        age = ((now or datetime.now(timezone.utc)) - stamp).total_seconds()
        window = runtime["valid_seconds"]
        return type(window) is int and 0 < window <= 90 and -5 <= age <= window
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False

def extra_rows(path, mode):
    """Interpret explicit local exports as inert text; never resolve references."""
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("export too large")
    data = json.loads(raw.decode("utf-8-sig"))
    if mode == "plan" or isinstance(data, dict):
        if not isinstance(data, dict) or data.get("schema") != "piya-workbench/plan-v1":
            raise ValueError("unknown plan format")
        rows = data["tasks"] if mode == "plan" else list(reversed(data["recent_events"]))
    else:
        rows = data
    if not isinstance(rows, list) or len(rows) > 3000 or not all(isinstance(r,dict) for r in rows):
        raise ValueError("invalid rows")
    if mode == "plan":
        return [dict(name=str(r["name"]), label=str(r["state"]), runtime=data.get("runtime",{}), model=r.get("actual_model"),
                     effort=r.get("actual_effort"), summary=" · ".join(str(r[k]) for k in ("reason","evidence","accept") if r.get(k))) for r in rows]
    return [dict(name=str(r.get("recorded_at") or r.get("at") or "—"), label=str(r.get("action") or r.get("kind") or "—"),
                 model=r.get("worker"), effort=r.get("task"), summary=str(r.get("summary") or r.get("evidence") or "—")) for r in reversed(rows)]

def dpi():
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except (AttributeError, OSError):
                pass

def demo():
    return {"schema_version": 1, "updated_at": datetime.now(timezone.utc).isoformat(),
            "agents": [{"name":"示例验证员","state":"waiting","summary":"合成演示；没有实际运行智能体。"}],
            "tasks": [{"name":"检查示例排版","state":"waiting","summary":"示例任务，不会执行。"}]}

class Panel:
    def __init__(self, root, folder, path, plan=None, events=None):
        from tkinter import StringVar, Text
        from tkinter import ttk
        self.root, self.path = root, path
        folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(folder / "observations.sqlite3")
        self.extra = {k:p for k,p in (("plan",plan),("events",events or plan)) if p}
        self.previous_fresh = None
        self.extra_cached, self.extra_sig = {}, {}
        self.signature = None
        self.good = False
        self.timer = None
        self.rows = []
        self.snapshot = {"agents": [], "tasks": []}
        self.history = []
        root.title("Piya Workbench")
        root.minsize(560, 370)
        root.geometry("840x500")
        wrapper = ttk.Frame(root, padding=16)
        wrapper.pack(expand=True, fill="both")
        head = ttk.Frame(wrapper)
        head.pack(fill="x")
        ttk.Label(head, text="Piya Workbench", font="TkHeadingFont").pack(side="left")
        ttk.Button(head, text="立即刷新", command=lambda: self.refresh(True)).pack(side="right")
        self.status = StringVar()
        ttk.Label(wrapper, textvariable=self.status).pack(anchor="w", pady=(8, 10))
        nav = ttk.Frame(wrapper)
        nav.pack(fill="x")
        self.group = StringVar(value="plan" if plan else "agents")
        for key, label in ([("agents","智能体"),("tasks","任务"),("history","最近变化")] + [(k,{"plan":"调度计划","events":"执行记录"}[k]) for k in self.extra]):
            ttk.Radiobutton(nav, text=label, value=key, variable=self.group, command=self.render).pack(side="left", padx=(0,10))
        self.tree = ttk.Treeview(wrapper, columns=("name","state","model","effort"), show="headings", selectmode="browse")
        for k, label, w in (("name","名称",235),("state","状态",85),("model","模型",105),("effort","思考强度",95)):
            self.tree.heading(k,text=label)
            self.tree.column(k,width=w,minwidth=50,stretch=True)
        self.tree.pack(fill="both", expand=True, pady=10)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.detail())
        self.note = Text(wrapper, height=3, wrap="word", relief="flat", font="TkDefaultFont", state="disabled", takefocus=False)
        self.note.pack(fill="x")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def detail(self):
        sel = self.tree.selection()
        info = self.rows[int(sel[0])].get("summary", "") if sel and int(sel[0]) < len(self.rows) else ""
        self.note.configure(state="normal")
        self.note.delete("1.0","end")
        self.note.insert("1.0",info)
        self.note.configure(state="disabled")

    def render(self):
        group = self.group.get()
        self.rows = self.snapshot.get(group, [])
        if group in self.extra:
            self.rows = self.extra_cached.get(group, [])
        for k, h in zip(("name","state","model","effort"), ("时间","动作","执行者","任务") if group=="events" else ("名称","状态","实际模型","思考强度")):
            self.tree.heading(k,text=h)
        if group == "history":
            self.rows = [{"name":s,"summary":f"{a} 个智能体 · {t} 项任务"} for s,a,t in self.history]
        self.tree.delete(*self.tree.get_children())
        for i,r in enumerate(self.rows):
            label = r.get("label") or STATES.get(r.get("state"),"—")
            if group == "plan" and not plan_is_fresh(r.get("runtime")):
                if label in ("recommended","running","capacity","resource_busy","live_unrecorded","model_unavailable"):
                    label = "实况待确认"
            self.tree.insert("", "end", iid=str(i), values=(r["name"],label,r.get("model") or "—",r.get("effort") or "—"))
        self.detail()

    def refresh(self, force=False):
        if self.timer:
            self.root.after_cancel(self.timer)
            self.timer = None
        try:
            stat = self.path.stat()
            sig = (stat.st_mtime_ns,stat.st_size,stat.st_ino)
            if force or sig != self.signature or not self.good:
                obj = read_snapshot(self.path)
                self.history = observe(self.db,obj)
                self.snapshot, self.signature, self.good = obj, sig, True
                self.render()
            self.status.set(f'智能体 {len(self.snapshot["agents"])}   ·   任务 {len(self.snapshot["tasks"])}   ·   来源更新时间 {self.snapshot["updated_at"]}')
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.good = False
            msg = "等待首次快照" if isinstance(exc, FileNotFoundError) else "快照或历史库不可用"
            self.status.set(msg + (" · 保留上次可读数据" if self.signature else " · 暂无可显示数据"))
        for group, source in self.extra.items():
            try:
                stat = source.stat()
                sig = (stat.st_mtime_ns,stat.st_size,stat.st_ino)
                if force or self.extra_sig.get(group) != sig:
                    self.extra_cached[group] = extra_rows(source,group)
                    self.extra_sig[group] = sig
                    if self.group.get() == group:
                        self.render()
            except (OSError, ValueError, KeyError, TypeError):
                self.extra_sig.pop(group,None)
                if group == "plan":
                    self.extra_cached[group] = []
                    if self.group.get() == group:
                        self.render()
                self.status.set(self.status.get() + " · " + {"events":"执行记录","plan":"调度计划"}[group] + "未同步")
        plans = self.extra_cached.get("plan",[])
        if plans and "plan" in self.extra_sig:
            fresh = plan_is_fresh(plans[0].get("runtime"))
            if self.group.get() == "plan":
                self.status.set(f'计划任务 {len(plans)} · ' + ("实况观察有效" if fresh else "运行实况未知或已过期"))
            if fresh != self.previous_fresh:
                self.previous_fresh = fresh
                if self.group.get() == "plan":
                    self.render()
        self.timer = self.root.after(750, self.refresh)

    def close(self):
        if self.timer:
            self.root.after_cancel(self.timer)
        self.db.close()
        self.root.destroy()

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, default=default_dir())
    p.add_argument("--snapshot",type=Path)
    p.add_argument("--plan", type=Path, help="Explicit local coordinator plan JSON.")
    p.add_argument("--events", type=Path, help="Explicit sanitized JSON event list; never execute text.")
    p.add_argument("--demo",action="store_true",help="Isolated synthetic snapshot; never uses live data.")
    p.add_argument("--smoke",action="store_true",help="Test a withdrawn native window and exit.")
    args = p.parse_args()
    if args.smoke and not args.demo:
        p.error("--smoke requires --demo")
    temp = tempfile.TemporaryDirectory() if args.demo else None
    try:
        folder = Path(temp.name) if temp else args.data_dir
        path = folder / "snapshot.json" if temp else (args.snapshot or folder / "snapshot.json")
        if temp:
            atomic_write(path,demo())
        dpi()
        import tkinter as tk
        root = tk.Tk()
        if args.smoke:
            root.withdraw()
        panel = Panel(root,folder,path,None if temp else args.plan,None if temp else args.events)
        if args.smoke:
            try:
                assert panel.good and len(panel.tree.get_children()) == 1
                for kind in ("tasks","history","agents"):
                    panel.group.set(kind)
                    panel.render()
                    assert panel.tree.get_children()
                assert root.winfo_fpixels("1i") > 0
                root.update_idletasks()
            finally:
                panel.close()
        else:
            root.mainloop()
    finally:
        if temp:
            temp.cleanup()

if __name__ == "__main__":
    main()
