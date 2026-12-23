"""Build and independently verify a timestamped, public-only evidence directory."""
import argparse
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import attest
from measure import require
from suite import canonical, digest

PROOFS = ('signer.pem', 'COMPLETE.json', 'COMPLETE.sig', 'verification.json',
          'verification.sig', 'plan.tsr', 'COMPLETE.tsr', 'tsa.pem', 'tsa.crt')
KINDS = ('performance', 'correctness', 'embedded', 'reference', 'comparison')


def read(file):
    return json.loads(file.read_bytes())


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')


def status(root, manifest, *, recomputed=False, public=False):
    """Check the actual tokens, never infer verification from a status flag."""
    plan = manifest['plan_sha256']
    require(manifest['kind'] in KINDS and digest(root/'signer.pem') == manifest['signer_sha256'],
            'unexpected campaign or signer')
    attest.verify_local(root/'COMPLETE.json')
    start = end = None
    if manifest['plan_time']:
        require(digest(root/'plan.tsr') == manifest['plan_time'], 'plan timestamp changed')
        imprint = manifest['protocol_sha256'] if manifest['kind']=='performance' else plan
        start = attest.verify_time(root/'plan.json', imprint)
    if (root/'COMPLETE.tsr').exists():
        end = attest.verify_time(root/'COMPLETE.json')
    paired = start is not None and end is not None
    if paired:
        require(start <= end, 'timestamp order')
        # RFC 3161 responses can have one-second precision.
        require(int(start)*10**9 <= manifest['started_ns'] <= manifest['ended_ns'] <
                (int(end)+1)*10**9, 'run outside timestamp interval')
    performance = manifest['kind']=='performance'
    if performance and public:
        import audit
        require(paired and manifest['eligible'] is True, 'verified timestamps and comparison quality required')
        audit.verify(root/'report',manifest)
        recomputed = True
    allowed = paired and manifest['eligible'] is True and (not performance or recomputed)
    return dict(proof_sha256={name:digest(root/name) for name in ('plan.tsr','COMPLETE.tsr','tsa.pem','tsa.crt')
                              if (root/name).is_file()},
                signature='local', plan_timestamp=start is not None, result_timestamp=end is not None,
                plan_utc=utc(start) if start is not None else None,
                result_utc=utc(end) if end is not None else None,
                plan_sha256=plan, completion_sha256=digest(root/'COMPLETE.json'),
                recomputed=recomputed, publishable=allowed,
                **(dict(state='VERIFIED' if allowed else 'DESCRIPTIVE_ONLY',
                        protocol_sha256=manifest['protocol_sha256']) if performance else {}))


def evidence(manifest, checked):
    def item(title, value):
        return '<dt>'+title+'</dt><dd>'+escape(str(value))+'</dd>'
    ok = checked['publishable']
    state = '双时间戳已核验 · Verified' if ok else '仅本地 · Publication blocked'
    body = item('类型 / Scope', manifest['kind'])
    for key, label in [('plan','计划 / Plan'), ('result','完成 / Completion')]:
        body += item(label+' · UTC', checked[key+'_utc'] or '未核验 / Unverified')
        body += item('SHA-256', checked[('plan' if key=='plan' else 'completion')+'_sha256'])
    body += item('证据清单 / Receipt inventory · SHA-256', manifest['receipts_sha256'])
    body += item('本地签名公钥 / Signing key · SHA-256', manifest['signer_sha256'])
    links = ['<a href="'+name+'">'+name+'</a>' for name in PROOFS
             if name in PROOFS[:5] or name in checked['proof_sha256']]
    if 'protocol_sha256' in checked:
        body += item('事前协议时间戳摘要 / Timestamped protocol SHA-256',checked['protocol_sha256'])
        links += ['<a href="report/'+name+'.json">'+name+'.json</a>'
                  for name in ('protocol','observations','quality')]
    if ok:
        links += ['<a href="report/index.html">查看报告 / Report</a>']
        links += [f'<a href="inputs/{i}/evidence.html">来源 / Source {i}</a>'
                  for i in range(1,len(manifest.get('inputs',[]))+1)]
    return ("""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>可信证据 · Trust evidence</title>
<style>body{margin:0;background:#f6f8f6;color:#142c32;font:16px/1.65 system-ui}
header{background:#0d242b;color:white;padding:34px 6%}main{max-width:940px;margin:auto;padding:24px 6%}
h1{margin:0;font-size:clamp(22px,4vw,34px)}dl,nav{background:white;border:1px solid #d7dfdc;border-radius:14px;padding:22px}
dt{font-size:14px;color:#50666c}dd{margin:4px 0 14px;font:15px/1.6 monospace;overflow-wrap:anywhere}
nav{display:flex;flex-wrap:wrap;gap:14px}a{color:#076c59}code{overflow-wrap:anywhere}</style>
<header>nazozero / benchmarks<h1>可信证据 · Trust evidence</h1>""" + state + """</header>
<main><p>FreeTSA · RFC 3161 · SHA-256</p><dl>""" + body + '</dl><nav>' + ''.join(links) + """</nav>
<p>时间戳证明摘要在签发时已经存在。它不能证明测试公平、执行者身份或所有用例均通过。</p>
<p>Timestamping attests to existence at issuance. It does not certify fairness, identity or passing tests.</p>
<p>独立复核公开包 / Verify the public bundle with the repository tool</p>
<code>python3 -B nazo-state/publication.py PATH_TO_PUBLIC</code></main></html>""").encode()


def verify(site):
    """Offline, using only public files and the trusted verifier's pinned root."""
    require(site.is_dir() and not site.is_symlink() and
            not any(p.is_symlink() for p in site.rglob('*')), 'unexpected symlink')
    manifest = read(site/'COMPLETE.json')
    require(not (site/'INCOMPLETE').exists(), 'incomplete campaign')
    checked = status(site,manifest,public=True)
    require(checked['publishable'], 'two verified timestamps and eligible inputs required')
    attest.verify_local(site/'verification.json')
    require(checked == read(site/'verification.json'), 'verification record mismatch')
    require((site/'evidence.html').read_bytes() == evidence(manifest, checked), 'evidence page changed')
    expected = set(PROOFS) | {'evidence.html','report'}
    sources = manifest.get('inputs', [])
    if manifest['kind']=='comparison':
        require(sources and len(set(sources))==len(sources), 'missing or duplicate inputs')
        expected.add('inputs')
        inputs = site/'inputs'
        require({p.name for p in inputs.iterdir()} == {str(i+1) for i in range(len(sources))},
                'wrong input set')
        for i, checksum in enumerate(sources,1):
            folder = inputs/str(i)
            require(digest(folder/'COMPLETE.json') == checksum and
                    read(folder/'COMPLETE.json')['kind']=='correctness', 'source mismatch')
            verify(folder)
    else:
        require(not sources, 'unexpected inputs')
    require({p.name for p in site.iterdir()} == expected, 'unexpected public files')
    reports = manifest['reports']
    require('index.html' in reports and {p.name for p in (site/'report').iterdir()} == set(reports),
            'wrong report inventory')
    for name, checksum in reports.items():
        require(Path(name).suffix in ('.html','.js','.csv','.json') and
                digest(site/'report'/name)==checksum, 'report changed')
    return checked


def publish(root, sources=()):
    """Revalidate a private staging copy before making public/ visible."""
    require(not (root/'INCOMPLETE').exists(), 'incomplete campaign')
    manifest = read(root/'COMPLETE.json')
    require(manifest['plan_time'] and (root/'COMPLETE.tsr').is_file(), 'missing timestamp')
    require(digest(root/'plan.json')==manifest['plan_sha256'], 'plan changed')
    attest.verify_local(root/'plan.json')
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        site = Path(tmp)/'candidate'
        (site/'report').mkdir(parents=True)
        for name in (*PROOFS,'evidence.html'):
            shutil.copyfile(root/name,site/name)
        for name in manifest['reports']:
            require(Path(name).name==name and name not in ('.','..'), 'invalid report path')
            shutil.copyfile(root/'report'/name,site/'report'/name)
        for i, source in enumerate(sources,1):
            shutil.copytree(source/'public',site/'inputs'/str(i),symlinks=True)
        verify(site)
        require(not (root/'public').exists(), 'public output already exists')
        site.rename(root/'public')


def finish(root, private, checked, sources=()):
    (root/'verification.json').write_bytes(canonical(checked)+b'\n')
    attest.sign(root/'verification.json',private,False)
    (root/'evidence.html').write_bytes(evidence(read(root/'COMPLETE.json'),checked))
    if checked['publishable']:
        publish(root,sources)
    else:
        print('PUBLICATION BLOCKED: local evidence only',flush=True)


def submit(site):
    """Explicit opt-in. Push only a reverified copy, never the private run."""
    require(site.is_dir(),'publication blocked: no verified public bundle')
    verify(site)
    kind = read(site/'COMPLETE.json')['kind']
    require(kind in ('performance','comparison','correctness'), 'no website slot for this scope')
    section = 'resp' if kind=='performance' else 'correctness'
    remote = subprocess.check_output(['git','-C',str(Path(__file__).parent),'remote','get-url','origin'],
                                     text=True).strip()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)/'pages'
        def git(*args):
            subprocess.run(['git','-c','core.autocrlf=false',*args],cwd=work,check=True)
        work.mkdir()
        git('clone','--depth=1','--branch','gh-pages','--single-branch','--',remote,'.')
        dest = work/section/'public'
        require(dest.parent.is_dir() and not dest.parent.is_symlink(), 'invalid website layout')
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(site,dest,symlinks=True)
        checked = verify(dest)
        require(read(dest/'COMPLETE.json')['kind']==kind,'campaign changed')
        git('add','--',section+'/public')
        git('commit','-m','Publish verified '+kind+' '+checked['completion_sha256'][:16])
        git('push','origin','HEAD:gh-pages')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('site',type=Path)
    parser.add_argument('--publish',action='store_true',help='push verified bundle to origin/gh-pages')
    args = parser.parse_args()
    if args.publish:
        submit(args.site)
    else:
        print(json.dumps(verify(args.site),indent=2))
