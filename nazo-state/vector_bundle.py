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


EXTRA_SEALS = {"vector024":"aa69b24f267a832e3f7702cfca27d6bb399e38c24ff340e242980f4c8501c0ca",
               "vector023":"bf66e71adba9a57df78dfa604bdf27810990600dea9bb36b344a8f4a71d23f15",
               "vector022":"abb53d9ec4c4bfe1a22137d0b3549a360c070d91f9d53e8480b20c5947355c8c"}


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
                and digest(r/"COMPLETE.json")==EXTRA_SEALS.get(base.name),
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
    p,seal=check(root,base,standalone=base.name in EXTRA_SEALS)
    extra.campaign(root/"extra",folder)
    data=calculate(root,extra.dataset(folder),p)
    with ZipFile(dest,"x",compression=ZIP_DEFLATED,compresslevel=3) as z:
        for sub in (("extra",) if base.name in EXTRA_SEALS else ("glove","extra")):
            for file in PUBLIC:
                z.write(root/sub/file,sub+"/"+file)
        if base.name not in EXTRA_SEALS:
            z.write(root/"glove"/report.RESULT,"glove/"+report.RESULT)
        for key in sorted(seal["files"]):
            for ext in (".json",".sig"):
                z.write(root/"extra"/(key+ext),"extra/"+key+ext)
        z.writestr("summary.json",canonical(data))
    print(digest(dest))


def present(src):
    return (src/"arxiv768.zip").is_file() or (src/"arxiv768.zip.part0000").is_file()


ARXIV_PINS = {"024":"93766a6ba3b6031a5c809fd9febd843156bf8f2c7a172b666c22d8e8e5fbfd46",
              "023":"7dff922fdcfc307c25099379de398b4d337ebab081dc7b8d18376649707d0c04",
              "022":"fb8b95d277118e70e2a7976151365d234c11d4c17da3d22e5cfabd52077b5548"}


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
    for suffix,pin in ARXIV_PINS.items():
        if not (out/("vector"+suffix)).exists():
            continue
        part=src/f"arxiv{suffix}.zip"
        require(not part.is_symlink() and digest(part)==pin,
                "changed arXiv retest")
        shutil.copyfile(part,out/part.name)
        with TemporaryDirectory() as folder, ZipFile(out/part.name) as z:
            z.extractall(folder)
            plan,_=check(Path(folder),out/("vector"+suffix),standalone=True)
            report.compatible(original,plan)
            extra_data=json.loads(z.read("summary.json"))
        for key in ("rows","resources","mixed"):
            for item in extra_data[key]:
                require(item["name"]=="nazo","unexpected arXiv service")
                data[key].append(dict(item,name="nazo"+suffix))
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

# Pin the exported summaries and raw checkpoints together after full GloVe replay.
HIGH = {
    "high-recall.zip": "1f6c4d9d82e2c78cab7456721f91c313b098c3e94543d1b0c29e10414f2283dd",
    "high-dragonfly.zip": "6656bcc3ac86ac6aaf8b09a164d1a5d4f884d30e79ff3089853a67caff9f771d",
    "high-kevy.zip": "7eb94292ca9b1690f22de1a9e09beab1a877a6b34673e4f1a2bf5c73166886a1",
    "high-kividb.zip": "3e679ea546e57e7f823b6fb875ad91b805e854e2aa999732214901b763b29123",
    "high-nazo.zip": "54ef2e55ffe666754117bd17b30b4c8f61c44e9181f0ee420973f216e9396ec2",
    "high-redis.zip": "d0e1019b86a79f722df5ea984c427fbbacc32288989e7e0fa4cd4b931e981258"
}


def high_files(plan):
    files = {"high-recall.zip": [*PUBLIC, "summary.json", "targets.csv"]}
    for name in plan["order"]:
        files[f"high-{name}.zip"] = [
            f"{name}-build-{epoch}.{ext}" for epoch in range(plan["epochs"])
            for ext in ("json", "sig")
        ]
    return files


def export_high(root, source, out):
    import vector_high
    vector_high.campaign(root, source)
    out.mkdir(exist_ok=True, parents=True)
    pins = {}
    for archive, files in high_files(read(root, "plan.json")).items():
        with ZipFile(out/archive, "w", ZIP_DEFLATED) as z:
            for name in files:
                z.writestr(name, (root/name).read_bytes())
        pins[archive] = digest(out/archive)
    return pins


HIGH023 = {'high-recall.zip': '0d3182af755aa1bcaeb1a9b6c066eeb6d32b54aa248b933149859a7a8b210019', 'high-nazo.zip': 'a9fa18ff0be5a3098ba8b785ca8601574bc95a58be78e780af44f98bccbdcb33'}


HIGH_RELEASES = {"023": HIGH023, "024": {'high-nazo.zip': '1f1d4f14093ad898c28904ee80a6e30add31e6fcf37ecdca927dea29644af9d1', 'high-recall.zip': '8ff5feebb4dc7dafbc0e9450db631977fbaa74546755379873f7463a89644c43'}}


def stage_high(src, out):
    base, plan = high_batch(src, out, HIGH)
    if not any((src/("high"+k)).exists() for k in HIGH_RELEASES):
        return base
    def rows(folder):
        with (folder/"high-recall.csv").open(newline="", encoding="utf8") as f:
            return list(csv.reader(f))
    header, *original = rows(out)
    for suffix, pins in HIGH_RELEASES.items():
        if not (src/("high"+suffix)).exists():
            continue
        target = out/("high"+suffix)
        target.mkdir()
        added, newer = high_batch(src/("high"+suffix), target, pins)
        engine = read(out/("retest"+suffix), "plan.json")["engines"]["nazo"]
        require(newer["order"] == ["nazo"] and newer["servers"]["nazo"]["binary"] == engine["sha256"]
                and all(newer[k] == plan[k] for k in (
                    "protocol", "dataset", "count", "dim", "clients", "targets", "epochs", "grid",
                    "rounds", "controls", "min_ns", "min_queries", "metric", "k", "partition",
                    "query_count", "ties", "calibration"))
                and all(newer["environment"][k] == plan["environment"][k] for k in (
                    "cpu", "server", "client", "physical", "kernel", "filesystem")), "incompatible high recall release")
        base["summary"]["nazo"+suffix] = added["summary"]["nazo"]
        columns, *extra_rows = rows(target)
        require(header == columns and all(r[0] == "nazo" for r in extra_rows), "high recall CSV mismatch")
        original.extend(["nazo"+suffix, *r[1:]] for r in extra_rows)
    with (out/"high-recall.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(["nazo022" if r[0] == "nazo" else r[0], *r[1:]] for r in original)
    return base


def high_batch(src, out, pins):
    require(pins, "missing high recall evidence pins")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for archive, sha in pins.items():
            require(digest(src/archive) == sha, "unreviewed high recall bundle")
            with ZipFile(src/archive) as z:
                z.extractall(root)
            shutil.copyfile(src/archive, out/archive)
        plan = read(root, "plan.json")
        seal = read(root, "COMPLETE.json")
        summary = read(root, "summary.json")
        require(plan["protocol"] == "resp-vector-high-v1" and plan["formal"]
                and plan["signer"] == digest(root/"signer.pem")
                and set(high_files(plan)) == set(pins)
                and set(summary) == set(plan["order"]), "high recall plan mismatch")
        for name in ("plan.json", "COMPLETE.json"):
            attest.verify_local(root/name)
        hashes = {}
        for service in plan["order"]:
            for epoch in range(plan["epochs"]):
                key = f"{service}-build-{epoch}"
                path = root/f"{key}.json"
                attest.verify_local(path)
                hashes[key] = digest(path)
        require(seal["files"] == hashes and seal["plan"] == digest(root/"plan.json")
                and int(attest.verify_time(root/"plan.json")) * 10**9
                <= seal["start"] <= seal["end"]
                < (int(attest.verify_time(root/"COMPLETE.json")) + 1) * 10**9,
                "high recall evidence mismatch")
        shutil.copyfile(root/"targets.csv", out/"high-recall.csv")
        return dict(summary=summary, clients=plan["clients"][0], count=plan["count"],
                    dim=plan["dim"], targets=plan["targets"], cpu=len(plan["environment"]["server"])), plan
