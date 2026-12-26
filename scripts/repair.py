"""Codex 0.180 Windows. Byte-preserving, provider-scoped repair. No network or credentials."""
import argparse, collections, contextlib, datetime, hashlib, io, json, os, re, shutil
import sqlite3, subprocess, sys, tempfile, uuid
from pathlib import Path

MARK=b'"type":"ds_legacy"'
ORIG=b'"type":"reasoning"'
assert len(MARK)==len(ORIG)
def need(ok,s):
    if not ok: raise RuntimeError(s)
def sha(b):return hashlib.sha256(b).hexdigest()
def filehash(p):
    h=hashlib.sha256()
    with p.open('rb') as src:
        for chunk in iter(lambda:src.read(1048576),b''):h.update(chunk)
    return h.hexdigest()
def codec(b,pack):
    cmd="""const z=require('node:zlib'),fs=require('node:fs');
const a=fs.readFileSync(0);
const r=process.argv[1]==='pack'?z.zstdCompressSync(a,{params:{[z.constants.ZSTD_c_compressionLevel]:3,[z.constants.ZSTD_c_checksumFlag]:1}}):z.zstdDecompressSync(a,{maxOutputLength:1073741824});
process.stdout.write(r)"""
    return subprocess.run(['node','-e',cmd,'pack' if pack else 'read'],input=b,stdout=subprocess.PIPE,check=True,timeout=100).stdout
def plain(b,rel):return codec(b,False) if rel.endswith('.zst') else b
def decode(s):return json.loads(s)
def change(data,tid,scope=()):
    """Only response_item envelopes under a confirmed DeepSeek turn. Retain all bytes except equal-length type values."""
    need(data.endswith(b'\n'),'incomplete rollout')
    dst=bytearray(data); positions=[];deep=False;old=0;ambiguous=0;ctx=0;messages=0
    turns={}
    for raw in io.BytesIO(data):
        if b'"turn_context"' not in raw[:150]:continue
        event=decode(raw)
        if event.get('type')!='turn_context':continue
        info=event['payload'];key=info.get('turn_id')
        if key:turns.setdefault(key,set()).add(str(info.get('model','')))
    def is_ds(model):
        return bool(re.match(r'^(?:[A-Za-z0-9_.-]+/)?deepseek(?:-|$)',str(model),re.I))
    offset=0
    for n,line in enumerate(io.BytesIO(data)):
        rec=decode(line);k=rec.get('type');p=rec['payload']
        if n==0:
            need(k=='session_meta' and p.get('id')==tid and p.get('model_provider')=='openai','not an OpenAI thread')
            parent=p.get('forked_from_id')
            need(not parent or (parent!=tid and parent in scope),'fork parent must be in authorized scope: '+str(parent))
        elif k=='session_meta':raise RuntimeError('multiple session headers')
        if k=='event_msg' and p.get('type') in ('task_started','task_complete','turn_aborted','thread_rolled_back'):
            deep=False
        if k=='turn_context':
            deep=is_ds(p.get('model',''))
            ctx+=1
        if k=='compacted':
            for item in p.get('replacement_history') or []:
                need(not (item.get('type')=='reasoning' and item.get('content')),'embedded legacy item in compaction; manual review')
        if k=='response_item':
            if p.get('type')=='message':messages+=1
            if p.get('type')=='ds_legacy':old+=1
            if p.get('type')=='reasoning' and p.get('content'):
                c=p.get('content')
                owner=(p.get('internal_chat_message_metadata_passthrough') or {}).get('turn_id')
                models=turns.get(owner,set()) if owner else set()
                known=all(is_ds(x) for x in models) if models else deep
                if not known:ambiguous+=1
                elif isinstance(c,list) and len(c)==1 and isinstance(c[0],dict) and c[0].get('text')=='':ambiguous+=1
                else:
                    need(not p.get('summary') and isinstance(c,list) and len(c)==1 and isinstance(c[0],dict) and c[0].get('type')=='reasoning_text' and isinstance(c[0].get('text'),str),'unsupported reasoning shape')
                    need(line.count(ORIG)==1 and 0<=line.find(b'"payload":')<line.find(ORIG),'unexpected encoding')
                    pos=line.index(ORIG);test=decode(line.replace(ORIG,MARK,1))
                    need(test['payload']['type']=='ds_legacy','unexpected tag')
                    test['payload']['type']='reasoning'
                    need(rec==test,'non-target change')
                    dst[offset+pos:offset+pos+len(ORIG)]=MARK
                    positions.append(offset+pos)
        offset+=len(line)
    need(offset==len(data)==len(dst),'offset mismatch')
    stats={'new':len(positions),'prior':old,'ambiguous':ambiguous,'messages':messages,'contexts':ctx,'lines':n+1}
    return bytes(dst),positions,stats
def checkpath(home,r):
    rel=Path(r)
    need(not rel.is_absolute() and not rel.drive and '..' not in rel.parts and len(rel.parts)>=2 and rel.parts[0] in ('sessions','archived_sessions') and re.fullmatch(r'rollout-[a-zA-Z0-9_-]+\.jsonl(?:\.zst)?',rel.name),'unexpected relative path')
    p=home/rel
    need(p.resolve()==p and p.is_file() and p.stat().st_nlink==1,'link, missing or redirected rollout')
    return p
def guid(x):
    need(str(uuid.UUID(x))==x,'use full lowercase thread IDs');return x
def rows(home,ids):
    db=sqlite3.connect((home/'state_5.sqlite').as_uri()+'?mode=ro',uri=True,timeout=5)
    try:
        db.execute('pragma query_only=on')
        for tid in ids:
            row=db.execute("SELECT model_provider,model,rollout_path,archived,source FROM threads WHERE id=?",(tid,)).fetchone()
            need(row and row[0]=='openai' and row[1] and row[1].startswith('gpt-') and row[4] in ('vscode','cli'),'thread not using a supported OpenAI route')
            yield tid,row
    finally:db.close()
def inventory(home,ids):
    todo=dict(rows(home,ids));seen=set()
    for sub in ['sessions','archived_sessions']:
        for p in sorted((home/sub).rglob('rollout-*.jsonl*')):
            if not p.name.endswith(('.jsonl','.jsonl.zst')):continue
            matches=[i for i in todo if i in p.name]
            if not matches:continue
            need(len(matches)==1,'ambiguous segment')
            i=matches[0];rel=p.relative_to(home).as_posix()
            need(bool(todo[i][3])==(sub=='archived_sessions'),'archive mismatch')
            checkpath(home,rel)
            if Path(todo[i][2].removeprefix('\\\\?\\'))==Path(str(p).removesuffix('.zst')):seen.add(i)
            yield i,rel
    need(seen==set(ids),'thread index and rollout mismatch')
def manifest(run):
    return decode((run/'plan.json').read_bytes())
def prepare(home,ids,run):
    if run:
        need(not run.exists() and run!=home and home not in run.parents,'choose a new private directory outside Codex home')
        run.mkdir(parents=True,exist_ok=False)
    listing=list(inventory(home,ids));items=[]
    for tid,rel in listing:
        p=checkpath(home,rel);src=p.read_bytes()
        b=plain(src,rel);dst,positions,stats=change(b,tid,ids)
        print(tid, 'zstd' if rel.endswith('.zst') else 'jsonl',json.dumps(stats),flush=True)
        if not run:continue
        need(not stats['ambiguous'],'other providers have incompatible records; manual review')
        out=src if not positions else codec(dst,True) if rel.endswith('.zst') else dst
        for prefix,x in [('original',src),('fixed',out)]:
            q=run/prefix/rel;q.parent.mkdir(exist_ok=True,parents=True)
            with q.open('xb') as f:f.write(x);f.flush();os.fsync(f.fileno())
            need(filehash(q)==sha(x),'staged write failure')
        need(plain(out,rel)==dst,'compressed round trip failed')
        items.append(dict(tid=tid,rel=rel,stats=stats,before=sha(src),after=sha(out)))
    if run:
        plan={'version':1,'home':str(home),'ids':ids,'items':items,'time':datetime.datetime.now().isoformat()}
        (run/'plan.json').write_text(json.dumps(plan,indent=2),encoding='utf8')
        print('manifest sha256',filehash(run/'plan.json'))
def preflight(home,run,reverse=False,check=False):
    m=manifest(run)
    need(m['version']==1 and Path(m['home'])==home,'wrong home')
    ids=[guid(i) for i in m['ids']]
    need(set(inventory(home,ids))=={(x['tid'],x['rel']) for x in m['items']} and len(set(it['rel'] for it in m['items']))==len(m['items']),'scope drift')
    entries=[]
    for item in m['items']:
        r=item['rel'];p=checkpath(home,r)
        a=checkpath(run/'original',r);b=checkpath(run/'fixed',r)
        need(filehash(a)==item['before'] and filehash(b)==item['after'],'bad staged hash')
        data=a.read_bytes();fixed,positions,stats=change(plain(data,r),item['tid'],ids)
        need(stats==item['stats'] and not stats['ambiguous'] and plain(b.read_bytes(),r)==fixed,'not a pure type change')
        src,dst=(b,a) if reverse else (a,b)
        expected=item['after'] if (reverse!=check) else item['before']
        need(filehash(p)==expected,'live conversation changed: '+item['tid']+'; no overwrite')
        if positions:entries.append((p,src,dst,positions))
    return entries
def fingerprint(p):
    st=p.stat()
    return st.st_ino,st.st_size,st.st_mtime_ns
@contextlib.contextmanager
def guard_zstd(p):
    # Disallow new or existing write handles while allowing a same-volume atomic rename.
    import ctypes,ctypes.wintypes as w
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,ctypes.c_void_p,w.DWORD,w.DWORD,w.HANDLE]
    create.restype=w.HANDLE
    handle=create(str(p),0x80000000,1|4,None,3,0,None)
    if handle==w.HANDLE(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:yield
    finally:kernel.CloseHandle(w.HANDLE(handle))
def locked_replace(tmp,p):
    # Modern Windows FileRenameInfoEx with POSIX semantics: the guarded old
    # destination remains open, while readers of the path see the new file.
    import ctypes,ctypes.wintypes as w
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    cf=kernel.CreateFileW
    cf.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,ctypes.c_void_p,w.DWORD,w.DWORD,w.HANDLE]
    cf.restype=w.HANDLE
    rename=kernel.SetFileInformationByHandle
    rename.argtypes=[w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD];rename.restype=w.BOOL
    name=str(p).encode('utf-16-le')
    class RenameInfo(ctypes.Structure):
        _fields_=[('flags',w.DWORD),('root',w.HANDLE),('size',w.DWORD),('path',ctypes.c_byte*(len(name)+2))]
    info=RenameInfo()
    info.flags=3;info.size=len(name)
    ctypes.memmove(ctypes.addressof(info)+RenameInfo.path.offset,name,len(name))
    h=cf(str(tmp),0x10000,7,None,3,0,None)
    if h==w.HANDLE(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:
        sys.audit('os.rename',str(tmp),str(p),-1,-1)
        if not rename(h,22,ctypes.byref(info),ctypes.sizeof(info)):raise ctypes.WinError(ctypes.get_last_error())
    finally:kernel.CloseHandle(w.HANDLE(h))
def atomic_copy(q,p,mtime,expected):
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=p.parent,prefix='.replay-',suffix='.tmp',delete=False) as t:
            tmp=Path(t.name)
            with q.open('rb') as s:shutil.copyfileobj(s,t,1048576)
            t.flush();os.fsync(t.fileno())
        need(filehash(tmp)==filehash(q),'atomic staging failed')
        os.utime(tmp,ns=(mtime,mtime))
        with guard_zstd(p):
            need(filehash(p)==expected,'concurrent compressed change')
            locked_replace(tmp,p)
    finally:
        if tmp and tmp.exists():tmp.unlink()
def patch(f,offsets,old,new):
    for pos in offsets:
        f.seek(pos);v=f.read(len(old))
        if v==new:continue
        need(v==old,'tag conflict')
        f.seek(pos);need(f.write(new)==len(new),'short write')
    f.flush();os.fsync(f.fileno())
def write(home,run,reverse,permit,confirmation):
    need(os.name=='nt','apply is Windows only')
    import msvcrt
    need(confirmation==filehash(run/'plan.json'),'explicit matching plan digest required')
    ids=manifest(run)['ids']
    need(os.environ.get('CODEX_THREAD_ID') not in ids,'cannot patch this active thread')
    entries=preflight(home,run,reverse)
    need(entries,'nothing to do')
    old,new=(MARK,ORIG) if reverse else (ORIG,MARK)
    journal=run/'pending.json'
    need(not journal.exists(),'unresolved journal; compare backups before proceeding')
    def ready():
        db=sqlite3.connect((home/'queue_1.sqlite').as_uri()+'?mode=ro',uri=True)
        try:
            need(not any(db.execute("select 1 from queued_items where thread_id=? limit 1",(i,)).fetchone() for i in ids),'pending turn')
        finally:db.close()
    ready()
    with contextlib.ExitStack() as stack:
        info={};handles={};modified=[]
        for p,src,dst,positions in entries:
            fp=fingerprint(p)
            if p.suffix=='.jsonl':
                f=stack.enter_context(p.open('r+b',buffering=0))
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,fp[1]+1)
                handles[p]=f
                h=hashlib.sha256()
                for part in iter(lambda:f.read(1048576),b''):h.update(part)
                need(h.hexdigest()==filehash(src),'open file drift')
            else:need(filehash(p)==filehash(src),'compressed file drift')
            info[p]=fp
        for i in ids:
            lock=home/'thread-writer-locks'/(i+'.lock')
            if lock.exists() and i not in permit:raise RuntimeError('check paused writer: '+i)
        ready()
        with journal.open('x') as w:
            json.dump({'reverse':reverse,'sha256':confirmation},w);w.flush();os.fsync(w.fileno())
        try:
            for p,src,dst,positions in entries:
                need(fingerprint(p)==info[p],'changed while preparing')
                tm=info[p][-1]
                if p in handles:
                    f=handles[p];modified.append((p,src,positions));patch(f,positions,old,new)
                    f.seek(0);h=hashlib.sha256()
                    for part in iter(lambda:f.read(1048576),b''):h.update(part)
                    need(h.hexdigest()==filehash(dst),'readback mismatch')
                    os.utime(p,ns=(tm,tm))
                else:
                    atomic_copy(dst,p,tm,filehash(src));modified.append((p,src,positions))
                    need(filehash(p)==filehash(dst),'compressed readback mismatch')
        except BaseException:
            for p,src,positions in reversed(modified):
                if p in handles:
                    patch(handles[p],positions,new,old)
                    os.utime(p,ns=(info[p][-1],)*2)
                else:atomic_copy(src,p,info[p][-1],filehash(run/('original' if reverse else 'fixed')/p.relative_to(home)))
            journal.unlink()
            raise
        journal.unlink()
    print('committed',len(modified),'files',flush=True)
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=['scan','prepare','apply','verify','undo'])
    ap.add_argument('--home',type=Path,default=Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex'))))
    ap.add_argument('--id',action='append',default=[])
    ap.add_argument('--run',type=Path)
    ap.add_argument('--confirm',default='')
    ap.add_argument('--paused',action='append',default=[])
    a=ap.parse_args();home=a.home.resolve();run=a.run.resolve() if a.run else None
    if a.mode=='scan' or a.mode=='prepare':
        ids=sorted({guid(i) for i in a.id});need(ids,'specify --id for each thread')
        need(run or a.mode=='scan','need new --run directory')
        prepare(home,ids,run if a.mode=='prepare' else None)
    else:
        need(run and not a.id,'use --run only, with prepared manifest')
        reverse=a.mode=='undo'
        if a.mode!='verify':write(home,run,reverse,a.paused,a.confirm)
        preflight(home,run,reverse,check=True)
        print('verified',len(manifest(run)['ids']),'threads')
if __name__=='__main__':main()
