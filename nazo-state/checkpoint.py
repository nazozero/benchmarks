"""Crash-safe local window commits. Private signing material stays outside evidence."""
import json
import os
from pathlib import Path
import tempfile
import time

import attest
import audit
import bench
import measure
from measure import require
from suite import canonical,digest


def sync(path):
    fd=os.open(path,os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)
    if os.name=='posix':
        sync(path.parent)


def inventory(folder):
    return {p.name:digest(p) for p in folder.iterdir() if p.name not in ('commit.json','commit.sig')}


class Journal:
    def __init__(self,root,private,placement):
        self.root=root
        self.raw=root/'raw'
        self.proof=root/'increment'
        self.plan=digest(self.proof/'plan.json')
        self.previous=self.plan
        self.private=private
        self.placement=placement
        self.stages=[]
        self.saved={p.name for p in self.raw.iterdir() if p.is_dir()}
        self.head=root/'head.json'
        self.expected=json.loads(self.head.read_bytes()) if self.head.exists() else None
        self.count=0

    def accept(self,key,folder):
        path=folder/'commit.json'
        record=json.loads(path.read_bytes())
        attest.openssl('dgst','-sha256','-verify',self.proof/'signer.pem',
                       '-signature',folder/'commit.sig',path)
        require(record['plan']==self.plan and record['previous']==self.previous
                and record['key']==list(key) and record['id']==folder.name
                and record['files']==inventory(folder),'invalid checkpoint chain')
        self.record(key,record['placement'],digest(path))
        self.saved.remove(folder.name)
        return json.loads((folder/'receipt.json').read_bytes())

    def record(self,key,placement,checksum):
        self.previous=checksum
        self.count+=1
        if self.expected and self.count==self.expected['count']:
            require(checksum==self.expected['digest'],'checkpoint head changed')
            self.expected=None
        if not self.stages or self.stages[-1]['placement']!=placement:
            self.stages.append(dict(first=list(key),placement=placement,count=0))
        self.stages[-1].update(last=list(key),head=checksum)
        self.stages[-1]['count']+=1

    def complete_prefix(self):
        require(not self.saved and self.expected is None,'missing or out-of-order checkpoint')

    def step(self,key,ident,run):
        folder=self.raw/ident
        if ident in self.saved:
            return self.accept(key,folder)
        self.complete_prefix()
        yield key
        # The directory rename is the commit point. A crash before it leaves
        # only a private temporary directory, never a partially reusable window.
        with tempfile.TemporaryDirectory(dir=self.root,prefix='.partial-') as tmp:
            work=Path(tmp)
            row=run(work)
            bench.write(work/'receipt.json',row)
            record=dict(key=list(key),id=ident,plan=self.plan,previous=self.previous,
                        files=inventory(work),placement=self.placement)
            path=work/'commit.json'
            bench.write(path,record)
            sig=attest.openssl('dgst','-sha256','-sign','/dev/stdin',path,data=self.private)
            (work/'commit.sig').write_bytes(sig)
            checksum=digest(path)
            for p in work.iterdir():
                sync(p)
            sync(work)
            work.rename(folder)
            sync(self.raw)
        self.record(key,self.placement,checksum)
        write(self.head,canonical(dict(count=self.count,digest=checksum)))
        return row


def verify_copy(root):
    proof=root/'increment'
    attest.verify_local(proof/'plan.json')
    attest.verify_time(proof/'plan.json')
    private=(root/'resume.pem').read_bytes()
    require(attest.openssl('pkey','-pubout',data=private)==(proof/'signer.pem').read_bytes(),
            'wrong checkpoint signing key')
    journal=Journal(root,private,None)
    commits=sorted((json.loads((journal.raw/n/'commit.json').read_bytes())['key'],n)
                   for n in journal.saved)
    for key,name in commits:
        journal.accept(key,journal.raw/name)
    journal.complete_prefix()
    return journal.previous


def window(journal,key,folder,cfg,engine,case,meta):
    def run(work):
        row=dict(meta,started_ns=time.time_ns())
        row.update(measure.window(cfg,engine,case,work))
        row['ended_ns']=time.time_ns()
        return row
    if journal:
        row=yield from journal.step(key,folder.name,run)
    else:
        yield key
        folder.mkdir()
        row=run(folder)
        bench.write(folder/'receipt.json',row)
    proof=audit.sanitize(row,*[json.loads((folder/(k+'.json')).read_bytes()) for k in ('measure','warmup')])
    proof['row']['control']=meta['control']
    return proof
