"""Automatic local signatures and digest-only RFC 3161 timestamping."""
from datetime import datetime, timezone
import hashlib
import os
import subprocess
from urllib.request import Request, urlopen

from measure import require
from suite import digest

ROOT_PIN = 'a6379e7cecc05faa3cbf076013d745e327bbbaa38c0b9af22469d4701d18aabc'


def openssl(*args, data=None):
    proc = subprocess.run(['openssl',*map(str,args)], input=data, capture_output=True, timeout=12,
                          env={**os.environ,'LC_ALL':'C'})
    require(proc.returncode == 0, 'OpenSSL verification failed: '+str(args[0]))
    return proc.stdout


def keys(root):
    private = openssl('genpkey','-algorithm','EC','-pkeyopt','ec_paramgen_curve:P-256')
    (root/'signer.pem').write_bytes(openssl('pkey','-pubout',data=private))
    return private


def verify_local(file):
    openssl('dgst','-sha256','-verify',file.parent/'signer.pem',
            '-signature',file.with_suffix('.sig'),file)


def verify_time(file, checksum=None, query=None):
    ca = file.parent/'tsa.pem'
    require(hashlib.sha256(openssl('x509','-in',ca,'-outform','DER')).hexdigest()==ROOT_PIN
            and ca.read_bytes().count(b'-----BEGIN ')==1, 'unexpected TSA root')
    response = file.with_suffix('.tsr')
    source = ['-queryfile','/dev/stdin'] if query else ['-digest',checksum or digest(file)]
    openssl('ts','-verify',*source,'-in',response,'-CAfile',ca,
            '-untrusted',file.parent/'tsa.crt',data=query)
    raw = openssl('ts','-reply','-in',response,'-text').decode()
    line = next((s.strip() for s in raw.splitlines() if s.startswith('Time stamp:')), '')
    value = line.removeprefix('Time stamp:').strip()
    fmt = '%b %d %H:%M:%S' + ('.%f' if '.' in value else '') + ' %Y GMT'
    return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc).timestamp()


def fetch(path, query=None):
    request = Request('https://freetsa.org/'+path,data=query,
                      headers={'Content-Type':'application/timestamp-query'} if query else {})
    for attempt in range(3):
        try:
            response = urlopen(request, timeout=12)
            break
        except OSError:
            if attempt == 2:
                raise
    with response:
        require(response.url.startswith('https://freetsa.org/'),'unexpected TSA redirect')
        return response.read(131072)


def sign(file, private, online, *, imprint=None):
    file.with_suffix('.sig').write_bytes(openssl('dgst','-sha256','-sign','/dev/stdin',file,data=private))
    verify_local(file)
    if not online:
        return 'offline'
    try:
        for name, remote in [('tsa.pem','cacert.pem'),('tsa.crt','tsa.crt')]:
            path = file.parent/name
            if not path.exists():
                path.write_bytes(fetch('files/'+remote))
        query = openssl('ts','-query','-digest',imprint or digest(file),'-sha256','-cert')
        file.with_suffix('.tsr').write_bytes(fetch('tsr',query))
        verify_time(file,query=query)
        return 'verified'
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
        file.with_suffix('.tsr').unlink(missing_ok=True)
        print('No verified timestamp:',type(exc).__name__,flush=True)
        return 'unavailable'
