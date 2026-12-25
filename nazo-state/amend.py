"""Signed, campaign-specific warmup amendment. Original plans remain immutable."""
import base64
import json
import tempfile
from pathlib import Path
import attest
from measure import require
from suite import digest

FILES={'measure.py','report.py','extended.py','incremental.py','increments.py','fleet.py','amend.py'}
def source(old,policy):
    require(policy['before']==old and set(policy['changes'])==FILES,'wrong amendment sources')
    return dict(old,**policy['changes'])

def verify(folder,plan,blob):
    with tempfile.TemporaryDirectory() as tmp:
        t=Path(tmp)
        for a in ['change.json','change.sig','change.tsr','tsa.pem','tsa.crt']:
            (t/a).write_bytes(base64.b64decode(blob[a],validate=True))
        (t/'signer.pem').write_bytes((folder/'signer.pem').read_bytes())
        f=t/'change.json'
        attest.verify_local(f)
        stamp=attest.verify_time(f)
        policy=json.loads(f.read_bytes())
    prefix=policy['prefix'][next(iter(plan['engines']))]
    require(prefix['plan']==digest(folder/'plan.json') and policy['campaign']==plan['fleet']['campaign']
            and policy['warmup_seconds']==plan['warmup']==1 and policy['warmup_limit']==3
            and abs(stamp-policy['cutover_ns']/1e9)<60,'wrong warmup amendment')
    source(plan['tool'],policy)
    return policy

def boundary(plan,data):
    policy=plan['_change']
    prefix=policy['prefix'][next(iter(plan['engines']))]
    count=prefix['count']
    stages=data['stages']
    if count:
        require(stages[0]['count']==count and stages[0]['head']==prefix['digest'] and
                stages[0]['placement']['epoch']==0,'changed original prefix')
    for i,(_,start,end) in enumerate(plan['_timeline']):
        require((end<=policy['cutover_ns'] if i<count else start>=policy['cutover_ns']),
                'wrong cutover boundary')

def limit(plan,row):
    p=plan.get('_change')
    return 3 if p and row['started_ns']>=p['cutover_ns'] else None
