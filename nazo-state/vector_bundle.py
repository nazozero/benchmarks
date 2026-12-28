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
PREVIOUS = "60800a410653cb98f0be1d033d3e520436a9980d60a1a028052e623d8a1efb7b"
FILTERED = "03281191e1974dcc8a08cd518b18a963e1fd56119717389e0b46be541bd4b7a2"
RELEASE = "16b72291e68d892b34dd4fbce43a80dd1b8a0684ade090b31ad429a8caf1bbb6"
PUBLIC = ("plan.json","plan.sig","plan.tsr","COMPLETE.json","COMPLETE.sig",
          "COMPLETE.tsr","signer.pem","tsa.crt","tsa.pem")


def read(root, file):
    return json.loads((root/file).read_bytes())


def check(root, base, *, standalone=False, reduced=False):
    r=root/"extra"
    for name in ("plan.json","COMPLETE.json"):
        attest.verify_local(r/name)
    p=read(r,"plan.json")
    seal=read(r,"COMPLETE.json")
    require(p["protocol"] in ("resp-vector-extra-v1","resp-vector-extra-v2") and p["formal"]
            and p["signer"]==digest(r/"signer.pem")
            and p["sources"]==list(extra.HASHES)
            and seal["plan"]==digest(r/"plan.json")
            and int(attest.verify_time(r/"plan.json"))*1e9 <= seal["start"] <= seal["end"]
            < (int(attest.verify_time(r/"COMPLETE.json"))+1)*1e9, "invalid supplementary release")
    if standalone:
        require(p["servers"]==read(base,"plan.json")["servers"]
                and seal["files"].keys()=={f"12-nazo-build-{n}" for n in range(3)}
                and digest(r/"COMPLETE.json")=="abb53d9ec4c4bfe1a22137d0b3549a360c070d91f9d53e8480b20c5947355c8c",
                "unexpected standalone vector release")
    else:
        reuse=p["reuse"]
        require(reuse["baseline"]==digest(base/"plan.json")
                and reuse["seal"]==digest(base/"SUBSET.json"), "baseline mismatch")
        report.verify(root/"glove",capability_only=True)
        companion=read(root/"glove","plan.json")
        require(companion["servers"]=={n:p["servers"][n] for n in reuse["full"]}
                and set(reuse["reused"])==set(p["servers"])-set(reuse["full"])
                and companion["dataset"]==extra.GLOVE,"capability coverage")
    for key,h in seal["files"].items():
        if reduced and p["jobs"][key.rsplit("-build-",1)[0]][0] in report.RETIRED:
            continue
        f=r/(key+".json")
        require(f.parent==r and digest(f)==h,"wrong build digest")
        attest.verify_local(f)
        data=json.loads(f.read_bytes())
        require(data["key"]==key and data["plan"]==seal["plan"],"wrong checkpoint")
    return p,seal


def bounds(samples):
    durations = [x["elapsed_ns"] for x in samples]
    counts = [len(x["references"]) for x in samples]
    require(len(durations)==14 and min(durations)>=extra.LIMITS["min_ns"]
            and min(counts)>=extra.LIMITS["min_queries"], "short window")
    return dict(min_ns=min(durations), min_queries=min(counts), queries=sum(counts))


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
            stats.update(bounds(rounds+controls))
            prior=next((r for r in reversed(rows) if r["name"]==name and r["kind"]==kind and r["ef"]==ef),None)
            rows.append(dict(name=name,cpu=cpu,kind=kind,ef=ef,clients=n,
                             scale=stats["qps"][0]/prior["qps"][0] if prior else None,**stats))
        regular,controls=split([extra.mixed_score(inputs["top10"],seed,order,record)
                                for (seed,order),record in zip(schedule,[r for x in values for r in x["mix"]],strict=True)])
        mixed.append(dict(name=name,**bounds([r for x in values for r in x["mix"]]),**{k:median(r[k] for r in regular) for k in regular[0]}))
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


def present(src):
    return (src/"arxiv768.zip").is_file() or (src/"arxiv768.zip.part0000").is_file()


def stage(src,out):
    source=src/"arxiv768.zip"
    archive=out/source.name
    parts=sorted(src.glob("arxiv768.zip.part*"))
    require(not source.is_symlink() and bool(parts)!=source.exists(), "ambiguous vector archive")
    if parts:
        with archive.open("xb") as stream:
            for i,part in enumerate(parts):
                require(not part.is_symlink() and part.name==f"arxiv768.zip.part{i:04d}", "wrong archive part")
                with part.open("rb") as chunk:
                    shutil.copyfileobj(chunk,stream)
    else:
        shutil.copyfile(source, archive)
    reduced=(out/"vector"/report.BUILDS).is_file()
    require(digest(archive) in ((FILTERED,) if reduced else (RELEASE,PREVIOUS)),"changed vector archive")
    with TemporaryDirectory() as folder, ZipFile(archive) as z:
        z.extractall(folder)
        original,_=check(Path(folder),out/"vector",reduced=reduced)
        data=json.loads(z.read("summary.json"))
    if (out/"vector022").exists():
        part=src/"arxiv022.zip"
        require(not part.is_symlink() and digest(part)=="fb8b95d277118e70e2a7976151365d234c11d4c17da3d22e5cfabd52077b5548",
                "changed arXiv retest")
        shutil.copyfile(part,out/part.name)
        with TemporaryDirectory() as folder, ZipFile(out/part.name) as z:
            z.extractall(folder)
            plan,_=check(Path(folder),out/"vector022",standalone=True)
            report.compatible(original,plan)
            extra_data=json.loads(z.read("summary.json"))
        for key in ("rows","resources","mixed"):
            for item in extra_data[key]:
                require(item["name"]=="nazo","unexpected arXiv service")
                data[key].append(dict(item,name="nazo022"))
    with (out/"arxiv768.csv").open("w",encoding="utf8",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["service","workload","cpu","clients","ef","median_recall","minimum_recall",
                         "ops_s","p50_us","p95_us","query_p99_us","write_p99_us","shortest_window_ns","fewest_queries","queries_including_controls"])
        for r in data["rows"]:
            writer.writerow([r["name"],r["kind"],r["cpu"],r["clients"],r["ef"] or "default",
                             r["recall"][0],r["min_recall"],r["qps"][0],r["p50_us"][0],r["p95_us"][0],r["p99_us"][0],"",r.get("min_ns"),r.get("min_queries"),r.get("queries")])
        for r in data["mixed"]:
            writer.writerow([r["name"],"mix",data["resources"][0]["cpu"],1,"default",r["recall"],"",
                             r["ops_s"],"","",r["query_p99_us"],r["write_p99_us"],r.get("min_ns"),r.get("min_queries"),r.get("queries")])
    return data
