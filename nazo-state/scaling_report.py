"""Replay the independently timestamped recovery without treating it as COMPLETE."""
import csv
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import attest
import increments as inc
from measure import require
from suite import digest

PIN = '1701e68d764d6b245f06e53b2ae4b1592124bd0550c160deedfb5db8d35c9399'


def replay(archive, history):
    require(digest(archive) == PIN, 'unreviewed recovery archive')
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        with ZipFile(archive) as z:
            z.extractall(root)
        plan = root/'increment/plan.json'
        seal = root/'recovery/RECOVERY.json'
        for f in (plan, seal):
            attest.verify_local(f)
        p = json.loads(plan.read_bytes())
        m = json.loads(seal.read_bytes())
        review = json.loads((root/'review.json').read_bytes())
        require(m['kind']=='post-run-recovery' and not review['original_completion_signed']
                and digest(plan)==m['original_plan_sha256']==review['original_plan_sha256']
                and digest(seal)==review['recovery_sha256']
                and p['signer_sha256']==digest(plan.parent/'signer.pem'), 'wrong recovery binding')
        a,b = review['first_window_ns'],review['last_window_ns']
        require(int(attest.verify_time(plan))*10**9 <= a < b < m['recovery_ns']
                < (int(attest.verify_time(seal))+1)*10**9, 'wrong recovery interval')
        proofs = json.loads((root/'observations.json').read_bytes())
        rows = inc.summarize(p, proofs, dict(started_ns=a,ended_ns=b),digest(seal))
        require(len(proofs)==3808 and len(rows)==272 and
                sum(x['row']['control'] for x in proofs)==544, 'incomplete recovery')
        sources = {}
        for ref in {v for group in p['reuse'].values() for v in group.values()}:
            folder = history/'increments'/ref
            require(digest(folder/'COMPLETE.json')==ref,'wrong historical evidence')
            inc.ingest(folder,rows,sources)
        merged = inc.merge(p,rows)
        require(len(merged)==280,'incomplete scaling matrix')
        return merged


def combine(original, scaling):
    versions={r['db']:r['version'] for r in original}
    require(all(versions[r['db']]==r['version'] for r in original),'ambiguous base version')
    merged=list(original)
    seen={(r['db'],r['case']) for r in original}
    require(len(seen)==len(original),'duplicate original cell')
    for row in scaling:
        db=row['db']
        if versions.get(db)!=row['version']:
            db+='@'+row['version']
        key=db,row['case']
        if key not in seen:
            merged.append(dict(row,db=db,supplemental=True))
            seen.add(key)
    return merged


def stage(src, out):
    from pages import replace
    archive=src/'resp/scaling.zip'
    rows=replay(archive, src/'resp/measurements')
    resp=out/'resp'
    shutil.copyfile(archive,resp/'scaling.zip')
    releases=[s for s in ('023','024') if (src/'resp'/('scaling'+s)).exists()]
    for suffix in releases:
        release=src/'resp'/('scaling'+suffix)
        folder=resp/release.name
        folder.mkdir()
        for name in inc.PROOFS:
            require(not (release/name).is_symlink(), 'unexpected scaling evidence link')
            shutil.copyfile(release/name,folder/name)
        sources={}
        base,_=inc.ingest(resp/('retest'+suffix),{},sources)
        plan,cells=inc.ingest(folder,{},sources)
        require(plan.get('profile')==inc.SCALING and list(plan['engines'])==['nazo']
                and plan['engines']['nazo']['sha256']==base['engines']['nazo']['sha256']
                and {r['case'] for r in cells}=={r['case'] for r in rows}
                and len(cells)==40, 'wrong scaling release')
        rows.extend(dict(row,db='nazo'+suffix) for row in cells)
    with (resp/'measurements/scaling.csv').open('w',newline='',encoding='utf8') as f:
        writer=csv.DictWriter(f,sorted(set().union(*(r.keys() for r in rows))))
        writer.writeheader()
        writer.writerows(rows)
    measurements=resp/'measurements'
    summary=measurements/'summary.json'
    merged=combine(json.loads(summary.read_bytes()),rows)
    summary.write_text(json.dumps(merged,allow_nan=False,separators=(',',':')),encoding='utf8')
    with (measurements/'eight48.csv').open('w',newline='',encoding='utf8') as f:
        writer=csv.DictWriter(f,list(dict.fromkeys(k for row in merged for k in row)))
        writer.writeheader()
        writer.writerows(merged)
    replace(resp/'methods.html','</section>',"""<p data-en="The memory table includes CPU scaling. Matching service, build and workload entries use the original measurement once. Additional builds are labeled separately. The composite uses only shared workloads from the original comparison.">内存主表已包含多核扩展性。同一服务、构建及负载仅保留原表测量，其他构建单独标记。综合前沿只采用原对比组共同覆盖的负载。</p></section>""")
    block="""<article class="seal"><h3 data-en="CPU scaling · Seven recovered servers">多核扩展性 · 七库恢复结果</h3>
<p data-en="All 3,808 windows were replayed, including 544 A/A controls. The original signed plan and its timestamp were verified. The final CPU quota check failed before the original completion signature was created. A separate signer timestamped the raw archive digest after the run. This receipt does not attest to the interval before recovery.">已回放 3,808 个窗口，含 544 个 A/A 对照。原始计划签名及时间戳核验通过。最终 CPU 配额检查失败，原任务未生成完成签名。恢复时使用独立密钥签名，并为包含原始归档摘要的声明取得时间戳。该凭据不覆盖测量结束到恢复之间的时间。</p>
<a href="scaling.zip" download data-en="Plan, sanitized windows and recovery receipt ↓">计划、脱敏窗口及恢复凭据 ↓</a> · <a href="measurements/scaling.csv" download data-en="All scaling observations · CSV ↓">多核全量记录 · CSV ↓</a></article>"""
    for suffix in releases:
        links=' · '.join(f'<a download href="scaling{suffix}/{name}">{name}</a>' for name in inc.PROOFS)
        block+=f'<article class="seal"><h3>nazo-state {".".join(suffix)} · CPU scaling · RFC 3161</h3><p>'+links+'</p></article>'
    replace(resp/'trust.html','<!-- verified -->',block+'<!-- verified -->')
