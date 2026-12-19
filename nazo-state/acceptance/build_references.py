#!/usr/bin/env python3
"""Build pinned official server sources in a new owned directory; no benchmarks."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from accept import HERE, command_output, lock, save, sha


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
    for key in ['CC','CXX','CFLAGS','CPPFLAGS','LDFLAGS','MAKEFLAGS','MALLOC','REDIS_CFLAGS','REDIS_LDFLAGS','VALKEY_CFLAGS','VALKEY_LDFLAGS']:
        if os.environ.get(key):raise RuntimeError(f'unset build override {key}')
    pins=json.loads((HERE/'versions.json').read_text());results={}
    with lock():
        for name in ['redis','valkey']:
            source=out/(name+'-source');pin=pins[name]
            subprocess.run(['git','clone','--no-checkout',pin['repository'],str(source)],check=True)
            subprocess.run(['git','-C',str(source),'checkout','--detach',pin['commit']],check=True)
            if command_output(['git','-C',str(source),'status','--porcelain']):raise RuntimeError('source is not clean')
            files=subprocess.check_output(['git','-C',str(source),'ls-files','-z']).decode().split('\0')
            before={path:sha(source/path) for path in files if path and (source/path).is_file()}
            argv=['make','-j4','BUILD_TLS=no']
            with (out/(name+'-build.log')).open('x') as log:
                subprocess.run(argv,cwd=source,stdout=log,stderr=subprocess.STDOUT,check=True)
            if any(sha(source/path)!=digest for path,digest in before.items()):raise RuntimeError('tracked source changed during build')
            binary=source/'src'/(name+'-server')
            results[name]={'repository':pin['repository'],'commit':pin['commit'],'source_tree':command_output(['git','-C',str(source),'rev-parse','HEAD^{tree}']),
                           'tracked_sha256':before,'argv':argv,'cc_version':command_output(['cc','--version']),
                           'binary':str(binary),'binary_sha256':sha(binary),'version':command_output([str(binary),'--version'])}
        save(out/'reference-build.json',{'schema':'official-reference-build-v1','servers':results})
    print(out/'reference-build.json')


if __name__=='__main__':main()
