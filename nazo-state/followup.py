"""Replay the separately signed everysec follow-up without changing the cohort."""
import json
import shutil
import attest
from measure import require
from suite import digest

COMPLETE = 'd27126d0136a4165284f55a31a56a2439a77ae8a67b19a06352320eb3958f724'


def stage(src, dst, parent):
    from increments import PROOFS
    dst.mkdir()
    for name in (*PROOFS, 'result.json'):
        require(not (src/name).is_symlink(), 'unexpected link')
        shutil.copyfile(src/name, dst/name)
    require(digest(dst/'COMPLETE.json') == COMPLETE, 'unknown follow-up')
    manifest = json.loads((dst/'COMPLETE.json').read_bytes())
    plan = json.loads((dst/'plan.json').read_bytes())
    for f in ['plan.json', 'COMPLETE.json']:
        attest.verify_local(dst/f)
    start, end = [attest.verify_time(dst/f) for f in ['plan.json', 'COMPLETE.json']]
    require(int(start)*10**9 <= manifest['started_ns'] <= manifest['ended_ns'] < (int(end)+1)*10**9,
            'invalid follow-up interval')
    require(plan['parent'] == digest(parent/'plan.json') and plan['ack_after_write'] == 'no'
            and plan['mode'] == 'everysec' and digest(dst/'plan.json') == manifest['plan'],
            'wrong everysec follow-up')
    for f in ['observations.json', 'result.json']:
        require(digest(dst/f) == manifest[f], 'changed follow-up data')


def render(resp):
    from pages import replace
    from increments import PROOFS
    root = resp/'measurements'
    hosts = json.loads((root/'fleet.json').read_bytes())
    before = hosts['nazo'].get('original_everysec', hosts['nazo']['modes']['everysec'])
    after = json.loads((root/'ack-no/result.json').read_bytes())['everysec']
    html = """<div data-view="ack" hidden><h3>nazo-state 0.1.2 · everysec · ack-after-write</h3>
<p data-en="The 0.1.2 follow-up provides the matching no setting for version comparisons. The main run used yes. The follow-up used no. Both recovered 4,096 of 4,096 writes after process termination.">主测使用 yes，补测使用 no。版本对比使用补测的 no 设置。两次进程终止后均恢复了 4,096 条已确认写入。</p>
<div class="wrap"><table><thead><tr><th data-en="Workload">负载</th><th>yes · ops/s</th><th>no · ops/s</th><th>Δ ops/s</th><th>yes · P99 µs</th><th>no · P99 µs</th></tr></thead><tbody>"""
    for op in [*before['cases'], 'MIX · 300 s']:
        a,b = [x['stability'] if op == 'MIX · 300 s' else x['cases'][op] for x in (before,after)]
        html += (f"<tr><th>{op}</th><td>{a['ops_s']:,.0f}</td><td>{b['ops_s']:,.0f}</td>"
                 f"<td>{b['ops_s']/a['ops_s']-1:+.1%}</td><td>{a['p99_us']:,.0f}</td><td>{b['p99_us']:,.0f}</td></tr>")
    replace(resp/'results.html','<div class="links">',html+'</tbody></table></div></div><div class="links">')
    links = ' '.join(f'<a download href="measurements/ack-no/{f}">{f}</a>' for f in (*PROOFS,'result.json'))
    replace(resp/'trust.html','</section>',f'<article class="seal"><h3>nazo-state 0.1.2 · everysec · ack-after-write no</h3><code>{COMPLETE}</code>{links}</article></section>')
