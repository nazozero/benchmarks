"""Export only audited extra checkpoints and their signed capability companion."""
import csv
import json
import shutil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

import attest
from measure import require
from suite import digest, canonical
import vector_extra as extra
import vector_report as report

# Pinned after replay against both original 768-dimensional source shards.
RELEASE = "60800a410653cb98f0be1d033d3e520436a9980d60a1a028052e623d8a1efb7b"
PUBLIC = ("plan.json","plan.sig","plan.tsr","COMPLETE.json","COMPLETE.sig",
          "COMPLETE.tsr","signer.pem","tsa.crt","tsa.pem")


def read(root, file):
    return json.loads((root/file).read_bytes())


def check(root, base):
    r=root/"extra"
    for name in ("plan.json","COMPLETE.json"):
        attest.verify_local(r/name)
    p=read(r,"plan.json")
    seal=read(r,"COMPLETE.json")
    reuse=p["reuse"]
    require(p["protocol"]=="resp-vector-extra-v1" and p["formal"]
            and p["signer"]==digest(r/"signer.pem")
            and p["sources"]==list(extra.HASHES)
            and reuse["baseline"]==digest(base/"plan.json")
            and reuse["seal"]==digest(base/"SUBSET.json")
            and seal["plan"]==digest(r/"plan.json")
            and int(attest.verify_time(r/"plan.json"))*1e9 <= seal["start"] <= seal["end"]
            < (int(attest.verify_time(r/"COMPLETE.json"))+1)*1e9, "invalid supplementary release")
    report.verify(root/"glove",capability_only=True)
    companion=read(root/"glove","plan.json")
    require(companion["servers"]=={n:p["servers"][n] for n in reuse["full"]}
            and set(reuse["reused"])==set(p["servers"])-set(reuse["full"])
            and companion["dataset"]==extra.GLOVE,"capability coverage")
    for key,h in seal["files"].items():
        f=r/(key+".json")
        require(f.parent==r and digest(f)==h,"wrong build digest")
        attest.verify_local(f)
        data=json.loads(f.read_bytes())
        require(data["key"]==key and data["plan"]==seal["plan"],"wrong checkpoint")
    return p,seal


def calculate(root, inputs, p):
    rows,builds,mixed,unsupported=[],[],[],[]
    for job in p["order"]:
        name,cpu=p["jobs"][job]
        def epoch(i):
            return read(root/"extra",f"{job}-build-{i}.json")["value"]
        first=epoch(0)
        if first["status"]=="unsupported":
            unsupported.append(name)
            continue
        values=[first,epoch(1),epoch(2)]
        builds.append(dict(name=name,cpu=cpu,api=first["api"],filtered=first["filtered"],
                           seconds=median(x["ready_ns"] for x in values)/1e9,
                           inserts=median(p["count"]*1e9/x["insert_ns"] for x in values),
                           memory=median(x["pss_kib"] for x in values)/1024,
                           peak=max(x["peak_kib"] for x in values)/1024))
        schedule=[pair for i in range(3) for pair in extra.schedule(i)]
        def split(samples):
            regular, controls=[],[]
            for (seed,_),sample in zip(schedule,samples,strict=True):
                (regular if seed==len(regular) else controls).append(sample)
            require(len(regular)==12 and len(controls)==2,"round count")
            return regular,controls
        for key,(kind,ef,n) in extra.cases(first["ef"],first["filtered"],p["clients"]).items():
            rounds,controls=split([r for x in values for r in x["series"][key]])
            stats=report.summary(rounds,controls)
            prior=next((r for r in reversed(rows) if r["name"]==name and r["kind"]==kind and r["ef"]==ef),None)
            rows.append(dict(name=name,cpu=cpu,kind=kind,ef=ef,clients=n,
                             scale=stats["qps"][0]/prior["qps"][0] if prior else None,**stats))
        regular,controls=split([extra.mixed_score(inputs["top10"],seed,order,record)
                                for (seed,order),record in zip(schedule,[r for x in values for r in x["mix"]],strict=True)])
        mixed.append(dict(name=name,**{k:median(r[k] for r in regular) for k in regular[0]}))
    return dict(rows=rows,resources=builds,mixed=mixed,unsupported=unsupported,count=p["count"],dim=p["dim"])


def export(root,folder,base,dest):
    p,seal=check(root,base)
    extra.campaign(root/"extra",folder)
    data=calculate(root,extra.dataset(folder),p)
    with ZipFile(dest,"x",compression=ZIP_DEFLATED,compresslevel=3) as z:
        for sub in ("glove","extra"):
            for file in PUBLIC:
                z.write(root/sub/file,sub+"/"+file)
        z.write(root/"glove"/report.RESULT,"glove/"+report.RESULT)
        for key in sorted(seal["files"]):
            for ext in (".json",".sig"):
                z.write(root/"extra"/(key+ext),"extra/"+key+ext)
        z.writestr("summary.json",canonical(data))
    print(digest(dest))


def stage(src,out):
    archive=src/"arxiv768.zip"
    require(not archive.is_symlink() and digest(archive)==RELEASE,"changed vector archive")
    with TemporaryDirectory() as folder, ZipFile(archive) as z:
        z.extractall(folder)
        check(Path(folder),out/"vector")
        data=json.loads(z.read("summary.json"))
    shutil.copyfile(archive,out/archive.name)
    with (out/"arxiv768.csv").open("w",encoding="utf8",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["service","workload","cpu","clients","ef","median_recall","minimum_recall",
                         "ops_s","p50_us","p95_us","query_p99_us","write_p99_us"])
        for r in data["rows"]:
            writer.writerow([r["name"],r["kind"],r["cpu"],r["clients"],r["ef"] or "default",
                             r["recall"][0],r["min_recall"],r["qps"][0],r["p50_us"][0],r["p95_us"][0],r["p99_us"][0],""])
        for r in data["mixed"]:
            writer.writerow([r["name"],"mix",data["resources"][0]["cpu"],1,"default",r["recall"],"",
                             r["ops_s"],"","",r["query_p99_us"],r["write_p99_us"]])
    return data
