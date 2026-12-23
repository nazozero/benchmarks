"""Offline verification against separately obtained plan and completion digests."""
import argparse
import attest
import audit
import publication
import json
from pathlib import Path
import shutil
import tempfile

from bench import inventory, source, write
from measure import require
from report import report
from suite import ROOT, digest


def snapshot(root, plan):
    for name, expected in plan['source'].items():
        dest = root/'tool'/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT/name, dest)
        require(digest(dest) == expected, 'source changed during snapshot')


def seal(root, checksum):
    plan = publication.read(root/'plan.json')
    receipts = [publication.read(f) for f in (root/'raw').glob('*/receipt.json')]
    write(root/'COMPLETE.json', dict(plan_sha256=checksum,kind='performance',
          signer_sha256=plan.get('signer_sha256'),protocol_sha256=audit.imprint(plan,checksum),
          eligible=plan.get('timestamp_requested') is True and
                   publication.read(root/'report/quality.json')['state']=='QUALIFIED',
          started_ns=min(r['started_ns'] for r in receipts),ended_ns=max(r['ended_ns'] for r in receipts),
          receipts_sha256=digest(root/'raw/SHA256.json'),
          plan_time=digest(root/'plan.tsr') if (root/'plan.tsr').exists() else None, reports=inventory(root/'report')))
    print('completion sha256', digest(root/'COMPLETE.json'), flush=True)


def verify(root, checksum, completion, *, initial=False):
    require(not (root/'INCOMPLETE').exists(), 'incomplete campaign')
    require(digest(root/'COMPLETE.json') == completion, 'completion digest mismatch')
    manifest = json.loads((root/'COMPLETE.json').read_bytes())
    require(digest(root/'plan.json') == manifest['plan_sha256'] == checksum, 'plan digest mismatch')
    require(digest(root/'raw/SHA256.json') == manifest['receipts_sha256'], 'receipt digest mismatch')
    require({k:v for k,v in inventory(root/'tool').items() if '__pycache__' not in Path(k).parts}
            == source(), 'tool snapshot mismatch')
    require(inventory(root/'report') == manifest['reports'], 'published tables changed')
    plan = json.loads((root/'plan.json').read_bytes())
    require('signer_sha256' in plan and 'pilot_inventory' in plan, 'unsigned or uncalibrated campaign')
    require(digest(root/'signer.pem') == plan['signer_sha256'], 'signature key changed')
    require(inventory(root/'pilot') == plan['pilot_inventory'], 'pilot changed')
    require(json.loads((root/'pilot/pilot.json').read_bytes()) == plan['pilot'], 'pilot mismatch')
    attest.verify_local(root/'plan.json')
    require(manifest['kind']=='performance', 'unexpected campaign')
    require(manifest['protocol_sha256']==audit.imprint(plan,checksum),'protocol digest mismatch')
    require(manifest['eligible']==(plan['timestamp_requested'] and
            publication.read(root/'report/quality.json')['state']=='QUALIFIED'),'eligibility mismatch')
    for file in (root/'raw').glob('*/receipt.json'):
        row = publication.read(file)
        require(manifest['started_ns']<=row['started_ns']<=row['ended_ns']<=manifest['ended_ns'],
                'receipt time')
    with tempfile.TemporaryDirectory() as tmp:
        regenerated = Path(tmp)/'report'
        report(root/'raw', checksum, regenerated)
        require(inventory(regenerated) == manifest['reports'], 'recomputed tables differ')
    status = publication.status(root, manifest, recomputed=True)
    if not initial:
        attest.verify_local(root/'verification.json')
        require(json.loads((root/'verification.json').read_bytes()) == status, 'verification status mismatch')
    return status


def public_bundle(root):
    # Public entry point for a fresh export from existing local evidence.
    checked = verify(root,digest(root/'plan.json'),digest(root/'COMPLETE.json'))
    require(checked['publishable'], 'two verified timestamps required')
    publication.publish(root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--completion',required=True)
    args = parser.parse_args()
    verify(args.root,args.plan,args.completion)
    print('Verified evidence inventory and recomputed tables')
