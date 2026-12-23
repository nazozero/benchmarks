"""Offline verification against separately obtained plan and completion digests."""
import argparse
import attest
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
    write(root/'COMPLETE.json', dict(plan_sha256=checksum,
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
    attest.verify_local(root/'COMPLETE.json')
    times = []
    if manifest['plan_time']:
        require(digest(root/'plan.tsr') == manifest['plan_time'], 'plan timestamp changed')
        times.append(attest.verify_time(root/'plan.json'))
    if (root/'COMPLETE.tsr').exists():
        times.append(attest.verify_time(root/'COMPLETE.json'))
    if len(times)==2:
        require(times[0]<=times[1], 'timestamp order')
        for file in (root/'raw').glob('*/receipt.json'):
            row = json.loads(file.read_bytes())
            require(times[0]<=row['started_ns']/1e9<=row['ended_ns']/1e9<times[1]+1,'receipt time')
    print('Verified timestamps:',len(times),'of 2')
    status = dict(recomputed=True, signature='local',plan_timestamp=bool(manifest['plan_time']),
                  result_timestamp=(root/'COMPLETE.tsr').exists(),plan_sha256=checksum,completion_sha256=completion)
    if not initial:
        attest.verify_local(root/'verification.json')
        require(json.loads((root/'verification.json').read_bytes()) == status, 'verification status mismatch')
    with tempfile.TemporaryDirectory() as tmp:
        regenerated = Path(tmp)/'report'
        report(root/'raw', checksum, regenerated)
        require(inventory(regenerated) == manifest['reports'], 'recomputed tables differ')
    return status


def public_bundle(root):
    """Only verified report files and the proofs that bind them. No raw run directories."""
    site = root/'public'
    report_dir = site/'report'
    report_dir.mkdir(parents=True,exist_ok=False)
    manifest = json.loads((root/'COMPLETE.json').read_bytes())
    for name,expected in manifest['reports'].items():
        require(Path(name).name==name and Path(name).suffix in ('.html','.js','.csv'), 'unexpected public file')
        dest=report_dir/name
        shutil.copyfile(root/'report'/name,dest)
        require(digest(dest)==expected, 'public copy differs')
    for name in ('signer.pem','COMPLETE.json','COMPLETE.sig','verification.json','verification.sig',
                 'plan.tsr','COMPLETE.tsr','tsa.pem','tsa.crt'):
        if (root/name).is_file():
            shutil.copyfile(root/name,site/name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--completion',required=True)
    args = parser.parse_args()
    verify(args.root,args.plan,args.completion)
    print('Verified evidence inventory and recomputed tables')
