"""Match bytes against public release digests. No local hash or path is transmitted."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile
from urllib.request import Request, urlopen

from suite import digest

PROJECTS = {'redis':'redis/redis','valkey':'valkey-io/valkey','nazo':'nazozero/nazo-state',
            'kevy':'goliajp/kevy','kividb':'kividbio/kividb','keydb':'Snapchat/KeyDB',
            'dragonfly':'dragonflydb/dragonfly','garnet':'microsoft/garnet',
            'memtier':'redis/memtier_benchmark'}


def releases(project):
    url = 'https://api.github.com/repos/'+PROJECTS[project]+'/releases?per_page=10'
    with urlopen(Request(url,headers={'User-Agent':'resp-benchmark'}),timeout=4) as response:
        return json.loads(response.read(4000000))


def contains(archive, binary, expected):
    def matches(stream):
        with stream:
            return hashlib.file_digest(stream,'sha256').hexdigest() == expected
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            return any(Path(m.filename).name==binary.name and m.file_size==binary.stat().st_size
                       and matches(z.open(m)) for m in z.infolist())
    with tarfile.open(archive) as t:
        return any(m.isfile() and Path(m.name).name==binary.name and m.size==binary.stat().st_size
                   and matches(t.extractfile(m)) for m in t)


def attested(project,binary,expected):
    # gh reads the local bundle. Do not submit a local executable digest for lookup.
    gh = shutil.which('gh')
    bundle = binary.with_name('sha256:'+expected+'.jsonl')
    if not gh or not bundle.is_file() or digest(binary)!=expected:
        return None
    repo = PROJECTS[project]
    try:
        subprocess.run([gh,'attestation','verify',str(binary),'--bundle',str(bundle),
                        '--repo',repo,'--signer-repo',repo,'--predicate-type','https://slsa.dev/provenance/v1'],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=8)
    except (OSError,subprocess.SubprocessError):
        return None
    return dict(kind='github_attestation',url='https://github.com/'+repo,
                version='SLSA · '+expected[:12],artifact=bundle.name,
                sha256=expected,asset_digest='sha256:'+digest(bundle))


def identify(project, binary, expected, online):
    if not online or project not in PROJECTS:
        return None
    binary = Path(binary).resolve()
    try:
        for release in releases(project):
            for asset in release.get('assets',[]):
                sha = asset.get('digest') or ''
                name = asset['name']
                if not asset['browser_download_url'].lower().startswith(
                        f'https://github.com/{PROJECTS[project]}/releases/download/'.lower()):
                    continue
                if not sha.startswith('sha256:') or Path(name).name != name:
                    continue
                if sha != 'sha256:'+expected:
                    archive = binary.parent/name
                    if not (archive.is_file() and 'sha256:'+digest(archive)==sha
                            and contains(archive,binary,expected)):
                        continue
                return dict(version=release['tag_name'],kind='official_binary',artifact=name,
                            url=asset['browser_download_url'],sha256=expected,asset_digest=sha)
    except (OSError, ValueError, KeyError, tarfile.TarError, zipfile.BadZipFile):
        pass
    return attested(project,binary,expected)
