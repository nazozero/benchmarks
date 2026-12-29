"""Replay the independently timestamped recovery without treating it as COMPLETE."""
import csv
import json
import shutil
from html import escape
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


def stage(src, out):
    from pages import replace
    archive=src/'resp/scaling.zip'
    rows=replay(archive, src/'resp/measurements')
    resp=out/'resp'
    shutil.copyfile(archive,resp/'scaling.zip')
    with (resp/'measurements/scaling.csv').open('w',newline='',encoding='utf8') as f:
        writer=csv.DictWriter(f,sorted(set().union(*(r.keys() for r in rows))))
        writer.writeheader()
        writer.writerows(rows)
    marker='<div class="bench-tabs" data-modes></div>'
    notice='<div data-notice="scaling" hidden><span data-en="7 servers · 128 connections · 12 rounds · 272 new results + 8 reused. Recovered after the final CPU quota check failed.">七库 · 128 连接 · 12 轮 · 新测 272 项，复用 8 项。最终 CPU 配额检查失败后从原始记录恢复。</span> <a href="#trust" data-en="Recovery evidence">恢复证据</a></div>'
    replace(resp/'results.html',marker,marker+notice+'<span hidden data-scaling="'+escape(json.dumps(rows,allow_nan=False,separators=(',',':')))+'"></span>')
    block="""<article class="seal"><h3 data-en="CPU scaling · Recovered results">多核扩展性 · 恢复结果</h3>
<p data-en="All 3,808 windows were replayed, including 544 A/A controls. The original signed plan and its timestamp were verified. The final CPU quota check failed before the original completion signature was created. A separate signer timestamped the raw archive digest after the run. This receipt does not attest to the interval before recovery.">已回放 3,808 个窗口，含 544 个 A/A 对照。原始计划签名及时间戳核验通过。最终 CPU 配额检查失败，原任务未生成完成签名。恢复时使用独立密钥签名，并为包含原始归档摘要的声明取得时间戳。该凭据不覆盖测量结束到恢复之间的时间。</p>
<a href="scaling.zip" download data-en="Plan, sanitized windows and recovery receipt ↓">计划、脱敏窗口及恢复凭据 ↓</a> · <a href="measurements/scaling.csv" download>CSV ↓</a></article>"""
    replace(resp/'trust.html','<!-- verified -->',block+'<!-- verified -->')
