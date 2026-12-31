"""Stage the GitHub Pages site only after every new public bundle verifies."""
import argparse
from pathlib import Path
import shutil

import publication
from measure import require
from suite import digest

# Pre-timestamp archive and empty performance page. Never accept new results here.
ARCHIVE = {
    'cases.csv':'42c0806f5b35ed885f5003eb58f08ade936c1557198655a4ae3f4f899970565d',
    'correctness/results.html':'43a102b5fe37d7dbca0cf725f5baa2172a9efa8db032e132331978e2fb32f5f4',
    'correctness/additional.html':'a22282837cf1a4a791fea69f0e827b218f982c3bcb7d29a0a23d4f02672d6573',
    'correctness/cases.html':'c1d561b8d710a2dd747e5a3265e093f3a4a6a76d9e431a3c31415a0156cb814c',
    'correctness/notes.html':'673564d9dc1dae0903e6ceb6904599e28d13e1df93feec74d169bfa190136476',
    'correctness/methods.html':'f31c1f2d709f0eccd8c8dd312bd51fdaaaeffff6cf2e0fc5ca873d5ae651cc9b',
    'resp/results.html':'a49ae2327625f0f36de3e094e82249a2e5cdc367a7451ac7c0610cf5619fa870',
}
STATIC = ['index.html','site.css','site.js','mark.svg','stack.svg','guide/index.html',
          'correctness/index.html','resp/index.html','resp/methods.html','resp/workloads.html',
          'resp/analysis.html','correctness/trust.html','resp/trust.html']


def replace(file, marker, text):
    html = file.read_text()
    require(html.count(marker)==1, 'missing insertion point: '+marker)
    file.write_text(html.replace(marker,text))


def attach(folder):
    site = folder/'public'
    checked = publication.verify(site)
    allowed = ('performance',) if folder.name=='resp' else ('correctness','comparison')
    require(publication.read(site/'COMPLETE.json')['kind'] in allowed, 'wrong report scope')
    block = ('<article class="seal"><span class="state" data-en="Verified timestamps">双时间戳已核验</span>'
             '<h3 data-en="Latest verified run">最近一次通过核验的运行</h3>')
    for name,key,label in [('plan','plan','计划 / Plan'),('result','completion','完成 / Completion')]:
        stamp = checked.get('protocol_sha256',checked['plan_sha256']) if key=='plan' else checked['completion_sha256']
        block += '<p>'+label+' · '+checked[name+'_utc']+'</p><code>'+stamp+'</code>'
    actions = ('<div class="actions"><a class="btn" href="public/report/index.html">'
               '<span data-en="Open verified report">查看正式报告</span> →</a>'
               '<a href="public/evidence.html"><span data-en="Signatures and tokens">签名和时间戳凭证</span> ↗</a></div>')
    replace(folder/'trust.html','<!-- verified -->',block+actions+'</article>')
    if folder.name=='resp':
        (folder/'results.html').write_text('<section data-page="results">'+block+actions+'</article></section>')
        replace(folder.parent/'index.html','<span class="state muted"><span data-en="No results yet">暂无实测结果</span>',
                '<span class="state"><span data-en="Verified timestamps">双时间戳已核验</span>')
        replace(folder.parent/'index.html','href="resp/#methods"><span data-en="Explore methods">了解测试方法',
                'href="resp/"><span data-en="Open results">查看实测结果')
    else:
        replace(folder/'index.html','<!-- latest -->',actions)
        if publication.read(site/'COMPLETE.json')['kind']=='comparison':
            import correctness_site
            correctness_site.render(folder,checked)


def build(src, out):
    for name,checksum in ARCHIVE.items():
        require(digest(src/name)==checksum,'unsigned replacement: '+name)
    out.mkdir()
    for name in [*STATIC,*ARCHIVE]:
        require(not (src/name).is_symlink(), 'symlink in site')
        (out/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src/name,out/name)
    measured = src/'resp'/'measurements'
    if measured.exists():
        import measurements
        require(not measured.is_symlink(), 'invalid measurements')
        evidence = measurements.build(measured, out/'resp'/'measurements')
        if not (src/'resp'/'public').exists():
            shutil.copyfile(Path(__file__).with_name('measurements.html'), out/'resp'/'results.html')
            replace(out/'index.html','<span class="state muted"><span data-en="No results yet">暂无实测结果</span>',
                    '<span class="state"><span data-en="8 servers · 12 rounds">八库实测 · 12 轮</span>')
            replace(out/'index.html','href="resp/#methods"><span data-en="Explore methods">了解测试方法',
                    'href="resp/"><span data-en="Open results">查看实测结果')
        block = ''
        if (measured/'increments').exists():
            import increments
            block = increments.describe(out)
        for batch, proof, services in evidence:
            block += ('<article class="seal"><h3>'+services+' · RFC 3161</h3><p>'+proof['plan_utc']+
                      ' → '+proof['result_utc']+'</p><code>'+proof['completion_sha256']+'</code>'
                      '<p><a href="measurements/'+batch+'/verification.json"><span data-en="Verification">核验记录</span> ↗</a> · '
                      '<a href="measurements/'+batch+'/report/quality.json"><span data-en="Quality checks">质量检查记录</span> ↗</a></p>')
            block += '<details><summary data-en="Download evidence">下载核验材料</summary>'
            for name in (*measurements.FILES, *publication.PROOFS):
                path = ('report/' if name in measurements.FILES else '') + name
                block += f'<a download href="measurements/{batch}/{path}">{name}</a> '
            block += '</details></article>'
        replace(out/'resp'/'trust.html','<!-- verified -->','<!-- verified -->'+block)
    if (src/'resp/scaling.zip').exists():
        import scaling_report
        scaling_report.stage(src,out)
    import vector_report
    vector_report.render(src/'resp',out/'resp')
    replace(out/'correctness/index.html','<a href="#notes">','<a href="#vectors"><span data-en="Vectors">向量检索</span></a><a href="#notes">')
    shutil.copyfile(Path(__file__).with_name('vector_checks.html'),out/'correctness/vectors.html')
    replace(out/'resp/index.html','<a href="#analysis">','<a href="#vectors"><span data-en="Vectors">向量检索</span></a><a href="#analysis">')
    for name in ('correctness','resp'):
        folder = src/name/'public'
        if folder.exists():
            require(not folder.is_symlink(), 'invalid bundle')
            shutil.copytree(folder,out/name/'public',symlinks=True)
            if name=="correctness" and (src/name/"supplement").exists():
                extra=src/name/"supplement"
                publication.verify(extra)
                require(publication.read(extra/"COMPLETE.json")["kind"]=="comparison","wrong supplement")
                shutil.copytree(extra,out/name/"supplement",symlinks=True)
            for release in ("retest023","retest024"):
                if name=="correctness" and (src/name/release).exists():
                    shutil.copytree(src/name/release,out/name/release,symlinks=True)
            attach(out/name)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    build(args.source,args.output)
