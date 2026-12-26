"""Offline, synthetic Windows CLI review. Contains no live paths or history."""
import contextlib, itertools, hashlib, json, msvcrt, os, pathlib, re, sqlite3, subprocess
import sys, tempfile, traceback

P = pathlib.Path
ROOT = P(__file__).resolve().parent
assert ROOT.name == "tests"
SCRIPT = ROOT.parent / "scripts" / "repair.py"
import shutil
NODE = P(shutil.which("node.exe") or "node.exe").resolve(strict=True)
PY = [sys.executable, "-I", "-S", "-B", "-X", "utf8"]
A, B, OTHER = ["12345678-9abc-4def-8123-" + x*12 for x in "abc"]
SECRET = "TOY_SENTINEL_r7"
STAMP = "2026-01-02T03:04:05.000Z"
DOCS = []
PIN = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()
def sha(b): return hashlib.sha256(b).hexdigest()
def check(condition, reason):
    if not condition: raise AssertionError(reason)
def env(folder, home):
    allowed = ("SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","OS","PROCESSOR_ARCHITECTURE")
    e = {k: os.environ[k] for k in allowed if k in os.environ}
    e.update({k:str(folder) for k in ("TEMP","TMP","USERPROFILE","HOME","APPDATA","LOCALAPPDATA")})
    e.update(CODEX_HOME=str(home), CODEX_THREAD_ID=OTHER, NODE_DISABLE_COMPILE_CACHE="1",
             PATH=os.pathsep.join((str(NODE.parent),str(P(sys.executable).parent),str(P(e["SYSTEMROOT"])/"System32"))))
    return e

# Raw, single-segment Zstandard frame, no dictionary or checksum.
# This fixture encoder is independent of the implementation's zlib compressor.
def frame(data):
    check(0 < len(data) < 131072, "raw block length")
    return (bytes.fromhex("28 b5 2f fd a0") + len(data).to_bytes(4,"little")
            + ((len(data)<<3)|1).to_bytes(3,"little") + data)
def unz(data):
    js = "process.stdin.pipe(require('node:zlib').createZstdDecompress()).pipe(process.stdout)"
    return subprocess.run([NODE,"-e",js],input=data,capture_output=True,check=True,
                          cwd=ROOT,env=env(ROOT,ROOT/".codex"),timeout=15).stdout

def line(kind, payload, eol=b"\n"):
    return json.dumps(dict(timestamp=STAMP,type=kind,payload=payload),
                      ensure_ascii=False,separators=(",",":")).encode()+eol
def meta(tid, **opts):
    return line("session_meta",dict(id=tid,model_provider="openai",cwd="C:\\toy",**opts))
def ctx(model, turn="t1", **kw):
    return line("turn_context",dict(turn_id=turn,model=model,**kw))
def response(kind, **fields):
    return line("response_item",dict(type=kind,**fields))
def msg(role, body):
    return response("message",role=role,content=[dict(type="output_text" if role=="assistant" else "input_text",text=body)])
def reason(kind="reasoning", text="内部 · "+SECRET, **extra):
    obj=dict(id="r0",summary=[],content=[dict(type="reasoning_text",text=text)],encrypted_content="toy-cipher")
    obj.update(extra)
    return response(kind,**obj)
def segment(tid, *records):
    return [meta(tid),*records]
def changed(**kw):
    return (reason(**kw),reason("ds_legacy",**kw))
def binary(records, fixed=False):
    return b"".join(r[int(fixed)] if isinstance(r,tuple) else r for r in records)
def offsets(b):
    rows=b.splitlines(keepends=True)
    return list(itertools.accumulate([0]+[len(row) for row in rows]))
def stats(records, new=0, prior=0, ambiguous=0):
    lines=[json.loads(r) for r in binary(records).splitlines()]
    return dict(new=new,prior=prior,ambiguous=ambiguous,lines=len(lines),
                messages=sum(x["type"]=="response_item" and x["payload"]["type"]=="message" for x in lines),
                contexts=sum(x["type"]=="turn_context" for x in lines))
def base(tid=A):
    return segment(tid,ctx("deepseek-v3"),msg("user","含中文 🧭 "+SECRET),changed(),msg("assistant","OK"))

class Toy:
    def __init__(self, folder):
        self.root=folder
        self.home=folder/".codex"
        self.home.mkdir()
        self.run=folder/"plan"
        self.state=self.home/"state_5.sqlite"
        self.queue=self.home/"queue_1.sqlite"
        self.db(self.state,"create table threads (id text primary key, model_provider text, model text, rollout_path text, archived integer, source text)")
        self.db(self.queue,"create table queued_items (thread_id text)")
        self.cases={}
        self.digest=None
        self.active=OTHER
        self.inject=False
        self.calls=0
    def db(self,path,sql,*params):
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute(sql,params)
    def add(self,tid,rows,*,zipfile=False,arch=False,page=1,index=True,extended=False,source="vscode"):
        sub="archived_sessions" if arch else "sessions/2026/01/02"
        logical=self.home/sub/f"rollout-2026-01-02T03-04-05-{tid}-p{page}.jsonl"
        p=P(str(logical)+".zst") if zipfile else logical
        p.parent.mkdir(exist_ok=True,parents=True)
        blob=binary(rows)
        p.write_bytes(frame(blob) if zipfile else blob)
        if index:
            self.db(self.state,"insert into threads values(?,?,?,?,?,?)",tid,"openai","gpt-5",
                    ("\\\\?\\" if extended else "")+str(logical),int(arch),source)
        self.cases[p]=(tid,rows,p.read_bytes())
        return p
    def snapshot(self):
        return {p.relative_to(self.home):p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
    def cli(self,mode,*args,fail=None):
        if sha(SCRIPT.read_bytes())!=PIN:
            raise SystemExit("Script revision differs. Review changes before running.")
        self.calls+=1
        assert self.home.is_relative_to(ROOT) and self.home.name==".codex"
        command=PY+[str(SCRIPT),mode,"--home",str(self.home)]
        if mode!="scan": command+=["--run",str(self.run)]
        if mode in ("apply","undo"): command+=["--confirm",self.digest or "0"*64]
        command+=list(map(str,args))
        e=env(self.root,self.home)
        e["CODEX_THREAD_ID"]=self.active
        if self.inject:
            e["RACE_FILE"]=str(self.inject)
            command=PY+["-c",RACE]+command[len(PY):]
        cp=subprocess.run(command,cwd=self.root,env=e,capture_output=True,timeout=35,encoding="utf8",errors="replace")
        note=(cp.stderr or cp.stdout).strip().splitlines()
        message=note[-1] if note else "(no output)"
        check(SECRET not in cp.stdout+cp.stderr,"fixture text leaked via CLI")
        if fail is None:
            check(cp.returncode==0,mode+" failed: "+message)
        else:
            check(cp.returncode!=0,mode+" unexpectedly accepted: "+message)
            check(fail in cp.stderr,mode+" failed for different reason: "+message)
        return cp.stdout
    def reject(self,mode,why,*args):
        before=self.snapshot()
        try: self.cli(mode,*args,fail=why)
        finally: check(self.snapshot()==before,mode+" changed home on refusal")
    def staged(self,*ids):
        before=self.snapshot()
        out=self.cli("prepare",*[v for tid in ids for v in ("--id",tid)])
        check(before==self.snapshot(),"prepare changed source")
        f=self.run/"plan.json"
        self.digest=sha(f.read_bytes())
        check(out.endswith("manifest sha256 "+self.digest+"\n"),"printed digest")
        return json.loads(f.read_bytes())
    def compare(self,p,actual=None,fixed=True):
        tid,records,raw=self.cases[p]
        got=(actual or p).read_bytes()
        if not fixed or not any(isinstance(r,tuple) for r in records):
            check(got==raw,"exact original bytes differ")
        plain=unz(got) if p.suffix==".zst" else got
        check(offsets(plain)==offsets(binary(records)),"uncompressed byte boundaries changed")
        check(plain==binary(records,fixed),"unexpected content difference")
    def scanned(self,*ids):
        before=self.snapshot()
        out=self.cli("scan",*[v for tid in ids for v in ("--id",tid)])
        check(before==self.snapshot(),"scan changed source")
        return [(i,c,json.loads(s)) for i,c,s in (row.split(" ",2) for row in out.splitlines())]

def test(name):
    def execute(fn):
        with tempfile.TemporaryDirectory(prefix="toy-",dir=ROOT) as directory:
            t=Toy(P(directory))
            try:
                detail=fn(t)
                result={"test":name,"pass":True,"detail":detail}
            except Exception as exc:
                result={"test":name,"pass":False,"detail":str(exc)}
                traceback.print_exc()
            result["calls"]=t.calls
            DOCS.append(result)
            print(json.dumps(result,ensure_ascii=False),flush=True)
    return execute

@test("mixed turns, paged and archived rollouts, independent Zstd frames, exact round trip")
def positive(t):
    usual=segment(A,ctx("gpt-5","u0"),msg("user","看 @src/测试.js 🦊 "+SECRET).replace(b"\n",b"\r\n"),
         reason(content=[],summary=[dict(type="summary_text",text="public summary")]),reason(content=None),
         ctx("DeepSeek-R1","u1"),changed(),msg("assistant",'literal "type":"reasoning"'),
         response("function_call",call_id="call1",name="test",arguments="{}"),
         response("function_call_output",call_id="call1",output="结果"),
         line("event_msg",dict(type="agent_message",message="event")),
         ctx("gpt-5","u2"),reason(content=[]),msg("user","go on"),ctx("vendor/deepseek-v3","u3"),
         changed(text="second synthetic token"),reason("ds_legacy"),msg("assistant","done"),
         line("compacted",dict(message="synthetic summary",replacement_history=[
             dict(type="message",role="user",content=[dict(type="input_text",text="keep")]),
             dict(type="reasoning",content=[],summary=[dict(type="summary_text",text="keep me")])])))
    p=t.add(A,usual,extended=True)
    middle=segment(A,ctx("deepseek-chat"),changed(),msg("assistant","第二页"))
    q=t.add(A,middle,page=2,index=False,zipfile=True)
    clean=segment(A,ctx("gpt-5"),reason(content=[]),msg("user","unaltered"))
    r=t.add(A,clean,page=3,index=False,zipfile=True)
    past=base(B)
    s=t.add(B,past,arch=True,zipfile=True,source="cli")
    t.add(OTHER,base(OTHER))
    original=t.snapshot()
    targets=[p,q,r,s]
    expected=[stats(usual,2,1),stats(middle,1),stats(clean),stats(past,1)]
    expect_scan=[(t.cases[f][0],"zstd" if f.suffix==".zst" else "jsonl",st) for f,st in zip(targets,expected)]
    check(t.scanned(B,A,A)==expect_scan,"initial scan counts")
    plan=t.staged(B,A,A)
    check(plan["ids"]==[A,B] and len(plan["items"])==4 and P(plan["home"])==t.home,"scope in plan")
    for entry,f,st in zip(plan["items"],targets,expected):
        rel=f.relative_to(t.home)
        check(rel.as_posix()==entry["rel"] and st==entry["stats"] and entry["tid"]==t.cases[f][0],"item identity")
        for sub,digest in [("original","before"),("fixed","after")]:
            copy=t.run/sub/rel
            t.compare(f,copy,sub=="fixed")
            check(sha(copy.read_bytes())==entry[digest],"copy hash")
    check("committed 3 files" in t.cli("apply"),"commit count")
    applied=t.snapshot()
    check(set(applied)==set(original),"home inventory changed")
    check({k for k in applied if applied[k]!=original[k]}=={f.relative_to(t.home) for f in (p,q,s)},"unexpected modified file")
    for f in targets:
        t.compare(f)
        check(f.read_bytes()==(t.run/"fixed"/f.relative_to(t.home)).read_bytes(),"live vs fixed")
    check("verified 2 threads" in t.cli("verify"),"verify status")
    check(t.scanned(A,B)==[(i,c,dict(st,new=0,prior=st["prior"]+st["new"])) for i,c,st in expect_scan],"rescanned counts")
    t.reject("apply","live conversation changed")
    check("committed 3 files" in t.cli("undo"),"undo count")
    check(t.snapshot()==original and not (t.run/"pending.json").exists(),"undo byte mismatches or stale journal")
    t.reject("undo","live conversation changed")
    check(t.scanned(A,B)==expect_scan,"restored scan")
    return dict(targets=len(targets),changed=3,tags=4,lines=sum(x["lines"] for x in expected),
                messages=sum(x["messages"] for x in expected),zstd=3,restored="all file bytes")

@test("non-empty reasoning under GPT, unknown model or missing context blocks a mixed batch")
def mixed(t):
    rows=segment(A,reason(),ctx("deepseek-chat"),changed(),ctx("gpt-5","t2"),reason(),
                 ctx("some-model","t3"),reason(),ctx("mydeepseek-v3","t4"),reason(),
                 ctx("deepseekish","t5"),reason())
    t.add(A,rows)
    check(t.scanned(A)==[(A,"jsonl",stats(rows,new=1,ambiguous=5))],"unexpected classification")
    t.reject("prepare","manual review","--id",A)
    check(not (t.run/"plan.json").exists(),"unsafe manifest emitted")

@test("previously repaired and clean segments are no-ops")
def noop(t):
    rows=segment(A,ctx("deepseek-r1"),reason("ds_legacy"),ctx("gpt-5"),reason(content=[]))
    t.add(A,rows,zipfile=True)
    check(t.scanned(A)==[(A,"zstd",stats(rows,prior=1))],"no-op counters")
    plan=t.staged(A)
    entry=plan["items"][0]
    check(entry["before"]==entry["after"],"no-op re-encoded")
    t.reject("apply","nothing to do")

@test("strict thread identity, route, archive status, logical rollout path and links")
def scope(t):
    p=t.add(A,base())
    t.reject("scan","use full lowercase","--id",A.upper())
    t.reject("scan","specify --id")
    t.reject("scan","supported OpenAI route","--id",B)
    for field,bad,err in [("model_provider","deepseek","supported OpenAI route"),
                          ("model","deepseek-v3","supported OpenAI route"),
                          ("source","subagent","supported OpenAI route"),
                          ("archived",1,"archive mismatch"),
                          ("rollout_path",str(t.home/"missing.jsonl"),"thread index and rollout mismatch")]:
        with contextlib.closing(sqlite3.connect(t.state)) as db:
            old=db.execute("select "+field+" from threads").fetchone()[0]
        t.db(t.state,"update threads set "+field+"=?",bad)
        t.reject("scan",err,"--id",A)
        t.db(t.state,"update threads set "+field+"=?",old)
    os.link(p,t.home/"toy-hardlink")
    t.reject("scan","link, missing or redirected","--id",A)

@test("invalid header, fork, duplicate header, compaction, unsupported layout and truncation")
def malformed(t):
    p=t.add(A,base())
    start=meta(A)+ctx("deepseek-v3")
    for bad,err in [(meta(B)+reason(),"not an OpenAI thread"),
            (meta(A).replace(b"openai",b"deepseek"),"not an OpenAI thread"),
            (meta(A,forked_from_id=B)+reason(),"fork parent must be in authorized scope"),
            (start+meta(A),"multiple session headers"),
            (start+line("compacted",dict(replacement_history=[json.loads(reason())["payload"]])),"embedded legacy"),
            (start+reason(summary=[dict(type="summary_text",text="keep")]),"unsupported reasoning shape"),
            (start+reason(content=[dict(type="reasoning_text",text="a")]*2),"unsupported reasoning shape"),
            (start+reason(content=[dict(type="text",text="abc")]),"unsupported reasoning shape"),
            (start+reason(text=None),"unsupported reasoning shape"),
            (start+reason().replace(b'"type":"reasoning"',b'"type": "reasoning"'),"unexpected encoding"),
            (start+reason().rstrip(),"incomplete rollout"),(start+b"{bad}\n","JSONDecodeError")]:
        p.write_bytes(bad)
        t.reject("scan",err,"--id",A)

@test("damaged Zstd is refused without modifying the rollout")
def corruption(t):
    p=t.add(A,base(),zipfile=True)
    p.write_bytes(b"not a Zstandard frame")
    t.reject("prepare","CalledProcessError","--id",A)

@test("new run directory outside home, correct home, plan confirmation and staged hashes")
def integrity(t):
    p=t.add(A,base())
    valid=t.run
    for invalid in (t.root,t.home/"staged"):
        t.run=invalid
        t.reject("prepare","new private directory","--id",A)
    t.run=valid
    t.staged(A)
    t.reject("apply","explicit matching plan digest","--confirm","f"*64)
    plan=t.run/"plan.json"
    original=plan.read_bytes()
    plan.write_bytes(original+b" ")
    t.reject("apply","explicit matching plan digest")
    plan.write_bytes(original)
    actual=t.home
    t.home=t.root/"other-toy"/".codex"
    t.home.mkdir(parents=True)
    t.reject("apply","wrong home")
    t.home=actual
    for folder in ("original","fixed"):
        staged=t.run/folder/p.relative_to(t.home)
        orig=staged.read_bytes()
        staged.write_bytes(orig+b"\n")
        t.reject("apply","bad staged hash")
        staged.write_bytes(orig)
    # Even a recomputed plan digest must not authorize changing a visible message.
    f=t.run/"fixed"/p.relative_to(t.home)
    f.write_bytes(f.read_bytes().replace(b'"OK"',b'"NO"'))
    obj=json.loads(original)
    obj["items"][0]["after"]=sha(f.read_bytes())
    plan.write_text(json.dumps(obj),encoding="utf8")
    t.digest=sha(plan.read_bytes())
    t.reject("apply","not a pure type change")

@test("active thread, journal, queue, writer markers, scoped paused override, OS file lock")
def busy(t):
    p=t.add(A,base())
    t.staged(A)
    t.active=A
    t.reject("apply","cannot patch this active thread","--paused",A)
    t.active=OTHER
    journal=t.run/"pending.json"
    journal.write_bytes(b"{}")
    t.reject("apply","unresolved journal")
    check(journal.read_bytes()==b"{}","pending journal touched")
    journal.unlink()
    t.db(t.queue,"insert into queued_items values(?)",A)
    t.reject("apply","pending turn","--paused",A)
    t.db(t.queue,"delete from queued_items")
    t.db(t.queue,"insert into queued_items values(?)",OTHER)
    marker=t.home/"thread-writer-locks"/(A+".lock")
    marker.parent.mkdir()
    marker.touch()
    t.reject("apply","check paused writer")
    t.reject("apply","check paused writer","--paused",B)
    before=t.snapshot()
    with p.open("r+b",buffering=0) as f:
        # Lock the one extra byte the writer requests, allowing the read-only hashes to finish.
        f.seek(0,2)
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        t.cli("apply","--paused",A,fail="Error")
    check(t.snapshot()==before and not journal.exists(),"lock was bypassed")
    t.cli("apply","--paused",A)
    t.compare(p)
    t.reject("undo","check paused writer")
    t.cli("undo","--paused",A)
    check(t.snapshot()==before,"paused round trip")

@test("added segment, edited live input, verify drift and new message before undo")
def drift(t):
    p=t.add(A,base())
    q=t.add(B,base(B),arch=True)
    t.staged(A,B)
    extra=t.add(A,base(),page=4,index=False)
    t.reject("apply","scope drift")
    extra.unlink()
    old=q.read_bytes()
    q.write_bytes(old+msg("user","late edit"))
    t.reject("apply","live conversation changed")
    q.write_bytes(old)
    t.cli("apply")
    prior=p.read_bytes()
    p.write_bytes(prior+msg("user","keep me"))
    t.reject("verify","live conversation changed")
    t.reject("undo","live conversation changed")
    check(p.read_bytes()==prior+msg("user","keep me"),"late message lost")
    t.compare(q)

@test("late replacement failure rolls back prior plain and Zstd writes")
def rollback(t):
    t.add(A,base())
    t.add(A,base(),index=False,page=2,zipfile=True)
    q=t.add(B,base(B),arch=True,zipfile=True)
    t.staged(A,B)
    with q.open("rb"):
        t.reject("apply","PermissionError")
    check(not (t.run/"pending.json").exists(),"journal remained")
    check(not list(t.home.rglob(".replay-*")),"staging file remained")
    t.cli("apply")
    for f in t.cases: t.compare(f)
    with q.open("rb"):
        t.reject("undo","PermissionError")
    t.cli("undo")
    for f in t.cases: t.compare(f,fixed=False)

@test("authorized parent and child are processed together, self-reference is refused")
def fork(t):
    t.add(B,base(B))
    child=[meta(A,forked_from_id=B)]+base()[1:]
    p=t.add(A,child)
    t.reject("prepare","fork parent must be in authorized scope","--id",A)
    t.run=t.root/"plan2"
    snapshot=t.snapshot()
    t.staged(A,B)
    t.cli("apply")
    for f in t.cases: t.compare(f)
    t.cli("undo")
    check(snapshot==t.snapshot(),"fork undo")
    p.write_bytes(meta(A,forked_from_id=A)+binary(child[1:]))
    t.reject("scan","fork parent must be in authorized scope","--id",A,"--id",B)

@test("concatenated Zstandard frames retain trailing tool result and message")
def multiframes(t):
    rows=base()+[response("function_call",name="synthetic",call_id="x",arguments="{}"),
                 response("function_call_output",call_id="x",output="data"),msg("user","tail")]
    p=t.add(A,rows,zipfile=True)
    raw=frame(binary(rows[:-2]))+frame(binary(rows[-2:]))
    p.write_bytes(raw)
    orig=t.snapshot()
    t.staged(A)
    t.cli("apply")
    try:
        t.compare(p)
    finally:
        t.cli("undo")
        check(t.snapshot()==orig,"multi-frame undo")

@test("do not mark empty reasoning_text as nonempty")
def empty_text(t):
    rows=segment(A,ctx("deepseek-v3"),reason(text=""),msg("assistant","kept"))
    p=t.add(A,rows)
    first=t.scanned(A)[0][2]
    if not first["new"]: return first
    t.staged(A)
    t.cli("apply")
    rewritten=b'"type":"ds_legacy"' in p.read_bytes()
    t.cli("undo")
    t.compare(p,fixed=False)
    check(not rewritten,'scan counted new=1 and apply retagged reasoning_text with text=""')

@test("do not infer a new turn's provider from the previous completed turn")
def stale(t):
    rows=segment(A,line("event_msg",dict(type="task_started",turn_id="t1")),
        ctx("deepseek-chat","t1"),changed(),line("event_msg",dict(type="task_complete",turn_id="t1")),
        line("event_msg",dict(type="task_started",turn_id="t2")),msg("user","new turn"),
        reason(text="second turn, unknown provider"),ctx("gpt-5","t2"),msg("assistant","ok"))
    p=t.add(A,rows)
    first=t.scanned(A)[0][2]
    if first["ambiguous"]:
        t.reject("prepare","manual review","--id",A)
        return first
    t.staged(A)
    t.cli("apply")
    actual=p.read_bytes()
    t.cli("undo")
    t.compare(p,fixed=False)
    check(actual==binary(rows,True),f"scan returned new={first['new']}, ambiguous={first['ambiguous']}; apply retagged a second turn before its context")

# An audit callback only simulates an independent late write. It does not
# alter the reviewed script, its functions, or the result of the replace call.
RACE = r"""
import os,sys,runpy
from pathlib import Path
target=Path(os.environ["RACE_FILE"]).resolve()
root=Path(os.environ["CODEX_HOME"]).resolve()
assert target.is_relative_to(root) and target.suffix==".zst"
def simulate(event,args):
    if event=="os.rename" and Path(args[1])==target:
        sibling=root.parent/"late.zst"
        if sibling.exists():
            target.write_bytes(sibling.read_bytes())
            sibling.unlink()
sys.addaudithook(simulate)
sys.argv=sys.argv[1:]
runpy.run_path(sys.argv[0],run_name="__main__")
"""
@test("concurrent Zstd update immediately before replacement (fault injection)")
def concurrent(t):
    rows=base()
    p=t.add(A,rows,zipfile=True)
    t.staged(A)
    late=t.root/"late.zst"
    more=msg("user","arrived after final check")
    late.write_bytes(frame(binary(rows)+more))
    t.inject=p
    t.reject("apply","PermissionError")
    check(late.exists(),"concurrent write unexpectedly succeeded")
    check(p.read_bytes()==frame(binary(rows)),"original changed after concurrency conflict")
    check(not (t.run/"pending.json").exists(),"journal retained")
    t.inject=False
    t.cli("apply")
    t.compare(p)
    t.cli("undo")
    t.compare(p,fixed=False)

if sha(SCRIPT.read_bytes())!=PIN: raise SystemExit("Script revision changed during validation.")
report={"script_sha256":PIN,"python":sys.version.split()[0],
        "node":subprocess.check_output([NODE,"-v"],cwd=ROOT,env=env(ROOT,ROOT/".codex"),text=True).strip(),
        "passed":sum(t["pass"] for t in DOCS),"groups":len(DOCS),"cli_calls":sum(t["calls"] for t in DOCS),
        "tests":DOCS}
print({k:v for k,v in report.items() if k!="tests"})
(ROOT/"results-final.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
sys.exit(int(report["passed"]!=report["groups"]))
