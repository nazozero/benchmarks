"""Timestamp a frozen correctness plan and seal a separate, redacted report."""
import csv
from pathlib import Path
import time

import attest
import publication
from measure import require
from suite import canonical, digest
from .tables import render, write_csv

# Proofs are verified separately. The raw inventory must not include its own seal.
EXCLUDED = set(publication.PROOFS) | {'evidence.html', 'SHA256.json'}


def inventory(root):
    return {str(f.relative_to(root)): digest(f) for f in root.rglob('*')
            if f.is_file() and f.relative_to(root).parts[0] != 'public'
            and str(f.relative_to(root)) not in EXCLUDED}


def check(root, plan):
    manifest = publication.read(root/'COMPLETE.json')
    require(manifest['kind']==plan['kind'] and manifest['plan_sha256']==digest(root/'plan.json')
            and manifest['signer_sha256']==plan['signer_sha256']
            and manifest['receipts_sha256']==digest(root/'SHA256.json'), 'incorrect evidence binding')
    attest.verify_local(root/'plan.json')
    checked = publication.status(root, manifest)
    attest.verify_local(root/'verification.json')
    require(checked == publication.read(root/'verification.json'), 'verification record mismatch')
    if checked['publishable']:
        require(publication.verify(root/'public') == checked, 'public copy differs')
    return checked


class Campaign:
    def __init__(self, root, kind, plan, offline):
        self.root = root
        self.online = not offline
        self.private = attest.keys(root)
        plan.update(kind=kind, signer_sha256=digest(root/'signer.pem'), timestamp_requested=self.online,
                    verifier={Path(m.__file__).name:digest(m.__file__) for m in (attest,publication)})
        file = root/'plan.json'
        file.write_bytes(canonical(plan)+b'\n')
        self.checksum = digest(file)
        print('plan timestamp',attest.sign(file,self.private,self.online),flush=True)
        print('plan sha256',self.checksum,flush=True)
        self.started = time.time_ns()

    def finish(self, eligible, sources=()):
        root = self.root
        ended = time.time_ns()
        plan = publication.read(root/'plan.json')
        require(digest(root/'plan.json')==self.checksum, 'plan changed')
        attest.verify_local(root/'plan.json')
        output = root/'report'
        output.mkdir()
        if plan['kind']=='reference':
            summary = publication.read(root/'reference.json')
            (output/'index.html').write_text('<meta charset="utf-8"><h1>Reference audit</h1>'
                '<a href="../evidence.html">可信证据 · Trust evidence</a><p>Upstream commands: '
                +str(int(summary['upstream_count']))+'</p><p>Successful upstream checks: '
                +str(int(summary.get('reference_only',{}).get('ok_lines',0)))+'</p>')
        else:
            redacted(root,plan)
        (root/'SHA256.json').write_bytes(canonical(inventory(root))+b'\n')
        manifest = dict(kind=plan['kind'], plan_sha256=self.checksum,
            signer_sha256=plan['signer_sha256'], started_ns=self.started, ended_ns=ended,
            receipts_sha256=digest(root/'SHA256.json'), inputs=plan.get('inputs',[]),
            plan_time=digest(root/'plan.tsr') if (root/'plan.tsr').exists() else None,
            reports={f.name:digest(f) for f in output.iterdir()},
            eligible=bool(eligible and self.online))
        file = root/'COMPLETE.json'
        file.write_bytes(canonical(manifest)+b'\n')
        print('result timestamp',attest.sign(file,self.private,self.online),flush=True)
        print('completion sha256',digest(file),flush=True)
        require(inventory(root)==publication.read(root/'SHA256.json'), 'evidence changed')
        publication.finish(root,self.private,publication.status(root,manifest),sources)


def redacted(root,plan):
    """Export named cases and statuses only. Arguments, traces and free text stay local."""
    with (root/'cases.csv').open(newline='') as f:
        header,*rows = csv.reader(f)
    kind = plan['kind']
    require(rows and header[0]=='case','missing cases')
    meta = dict(plan.get('scope',{}), label=plan.get('label'), sha=plan.get('binary_sha256'))
    if kind=='comparison':
        names = plan['names']
        require(header==['case',*names,'Details'],'unexpected comparison')
        records = [row[:-1] for row in rows]
        sections = [('Runs',['Name','SHA256'],list(zip(names,plan['binaries']))),
                    ('Cases',header,[row+[''] for row in records])]
        columns = header[:-1]
    else:
        expected = ([r['id'] for r in plan['rows']] if kind=='embedded' else
                    ([] if plan['contract_only'] else ['inventory'])+plan['selected'])
        require([r[0] for r in rows]==expected,'unexpected case list')
        for name,status,*_ in rows:
            require(publication.read(root/name/'result.json')['status']==status,'case status mismatch')
        columns = ['case','status']
        records = [r[:2] for r in rows]
        sections = [('Native API' if kind=='embedded' else 'Cases',columns,records)]
        meta.update(internal=plan.get('include_internal'),lua=plan.get('include_lua'),
                    minimal=plan.get('minimal'),contract_only=plan.get('contract_only'),
                    only=plan.get('only'))
    write_csv(root/'report/cases.csv',columns,records)
    render(root/'report/index.html',sections,meta)
