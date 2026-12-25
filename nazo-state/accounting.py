"""Server-only cgroup v2 accounting for native persistence workers."""
import base64,json,tempfile
from pathlib import Path
import attest,amend
from suite import digest
from measure import require

FILES={'accounting.py','incremental.py','increments.py','measure.py'}
NAMES=['kevy','keydb','redis','valkey']
def read(p):return json.loads(p.read_bytes())
def source(old,policy):
    require(policy['before']==old and set(policy['changes'])==FILES,'accounting source mismatch')
    return {**old,**policy['changes']}
def verify(folder,p,blob):
    with tempfile.TemporaryDirectory() as tmp:
        t=Path(tmp)
        for a in ['accounting.json','accounting.sig','accounting.tsr','tsa.pem','tsa.crt']:
            (t/a).write_bytes(base64.b64decode(blob[a],validate=True))
        (t/'signer.pem').write_bytes((folder/'signer.pem').read_bytes())
        f=t/'accounting.json'
        attest.verify_local(f)
        ts=attest.verify_time(f)
        policy=read(f)
    n=next(iter(p['engines']))
    require(policy['prefix'][n]['plan']==digest(folder/'plan.json') and abs(ts-policy['cutover_ns']/1e9)<60 and policy['method']=='cgroup-v2-cpu.stat+cpuset+sum-live-Pss','wrong accounting amendment')
    source(amend.source(p['tool'],p['_change']),policy)
    return policy
def boundary(p,data):
    policy=p['_cpu_change']
    h=policy['prefix'][next(iter(p['engines']))]
    s=data['stages'][0]
    require(s['count']==h['count'] and s['head']==h['digest'] and s['placement']['epoch']==2,'wrong checkpoint prefix')
    for i,(_,start,end) in enumerate(p['_timeline']):
        require((end<=policy['cutover_ns'] if i<h['count'] else start>=policy['cutover_ns']),'wrong CPU change boundary')
