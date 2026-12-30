"""Replay the separately signed everysec follow-up without changing the cohort."""
import json
import shutil
import attest
from measure import require
from suite import digest

COMPLETE = 'd27126d0136a4165284f55a31a56a2439a77ae8a67b19a06352320eb3958f724'


ACK023 = '01d16d1213abd5c3a39b62536baa4d1d56aae04d66f9e566f472bb40aa78589c'


KIVI = '7c954f0388d9c01807c2b5dae99e9a74282026c6d7ae8cab28fffcf1a02d2452'


def stage(src, dst, parent, expected=COMPLETE):
    from increments import PROOFS
    dst.mkdir()
    for name in (*PROOFS, 'result.json'):
        require(not (src/name).is_symlink(), 'unexpected link')
        shutil.copyfile(src/name, dst/name)
    require(digest(dst/'COMPLETE.json') == expected, 'unknown follow-up')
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


def release(src, dst, parent, name="nazo"):
    import fleet
    from suite import canonical
    kivi = name == 'kividb'
    stage(src, dst, parent, KIVI if kivi else ACK023)
    original = json.loads((parent/'plan.json').read_bytes())
    p = json.loads((dst/'plan.json').read_bytes())
    if kivi:
        require(digest(dst/'plan.json') == '8ae813c76da7af6273e9bfb8ca9db7052c22d851a52d4abbd30fde615dda46a1',
                'unexpected KiviDB campaign')
        original['_change'] = dict(cutover_ns=0)
    else:
        require(p['driver'] == {
                'fleet.py':'9fe8432354219971d178d93bd87ce2c419bd0dc283f6849929f175a363b2af2a',
                'run.py':'152d47c41909555dd4449d9ca214843fec5c05b5ec620ba3c9731d4fcee6a0a9'}, 'unexpected ACK driver')
    flag = '--aof-ack-after-write' if kivi else '--ack-after-write'
    require(p['parent_completion'] == digest(parent/'COMPLETE.json')
            and p['engine'] == original['engines'][name]
            and p['argv'][-4:] == ['--appendfsync','everysec',flag,'no']
            and p['server'] == original['environment']['server']
            and p['client'] == original['environment']['client']
            and canonical(p['jobs']) == canonical(list(fleet.jobs(original,'everysec'))),
            'incompatible ACK retest')
    manifest = json.loads((dst/'COMPLETE.json').read_bytes())
    observations = json.loads((dst/'observations.json').read_bytes())
    result = fleet.analyze(original, observations, manifest, manifest['started_ns'], modes=('everysec',))
    require(result == json.loads((dst/'result.json').read_bytes())
            and result['everysec']['status']=='ok', 'ACK retest replay mismatch')
    return result['everysec']


def render(resp):
    from pages import replace
    from increments import PROOFS
    root = resp/'measurements'
    hosts = json.loads((root/'fleet.json').read_bytes())
    html = '<div data-view="ack" hidden>'
    releases = [('nazo','0.1.2','measurements/ack-no',COMPLETE)]
    if 'nazo023' in hosts:
        releases.insert(0, ('nazo023','0.2.3','ack023',ACK023))
    if 'original_everysec' in hosts.get('kividb', {}):
        replace(resp/'methods.html','</section>',
                '<h3>KiviDB 1.3.0 · everysec</h3>'
                '<p data-en="The main table uses aof-ack-after-write no. Write ACK compares it with the original yes run. The follow-up used the same memtier build as the nazo-state 0.2.3 run. The three Rust clients match the original KiviDB run.">'
                '主表采用 aof-ack-after-write no。「写入确认」列出原测 yes 和补测 no 的结果。补测沿用 nazo-state 0.2.3 的 memtier 构建，三个 Rust 客户端与 KiviDB 原测相同。</p></section>')
        releases.insert(0, ('kividb','1.3.0','measurements/kivi-ack',KIVI))
    for name, version, folder, seal in releases:
        db, flag = ('KiviDB','aof-ack-after-write') if name=='kividb' else ('nazo-state','ack-after-write')
        title = f'{db} {version} · everysec · {flag}'
        host=hosts[name]
        html += comparison(title,host['original_everysec'],host['modes']['everysec'])
        links = ' '.join(f'<a download href="{folder}/{f}">{f}</a>' for f in (*PROOFS,'result.json'))
        replace(resp/'trust.html','</section>',f'<article class="seal"><h3>{title} no</h3><code>{seal}</code>{links}</article></section>')
    replace(resp/'results.html','<div class="links">',html+'</div><div class="links">')


def comparison(title,before,after):
    counts = []
    for mode in (before, after):
        r = mode['recovery']
        counts.append(f"{r['ack']-r['missing']-r['corrupt']:,}/{r['ack']:,}")
    html = f"""<h3>{title}</h3>
<p data-en="The main table uses no. Writes recovered after SIGKILL · yes {counts[0]} · no {counts[1]}">主表采用 no。进程强制终止后恢复的写入数 · yes {counts[0]} · no {counts[1]}</p>
<div class="wrap"><table><thead><tr><th data-en="Workload">负载</th><th>yes · ops/s</th><th>no · ops/s</th><th>Δ ops/s</th><th>yes · P99 µs</th><th>no · P99 µs</th></tr></thead><tbody>"""
    for op in [*before['cases'], 'MIX · 300 s']:
        a,b = [x['stability'] if op == 'MIX · 300 s' else x['cases'][op] for x in (before,after)]
        html += (f"<tr><th>{op}</th><td>{a['ops_s']:,.0f}</td><td>{b['ops_s']:,.0f}</td>"
                 f"<td>{b['ops_s']/a['ops_s']-1:+.1%}</td><td>{a['p99_us']:,.0f}</td><td>{b['p99_us']:,.0f}</td></tr>")
    return html+'</tbody></table></div>'
