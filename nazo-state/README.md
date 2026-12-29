# RESP2 benchmarks

**English** · [简体中文](README.zh-CN.md) · [Repository home](../README.md)

Compare throughput, P50, P99 and resource use across standalone RESP2 servers. The default chart shows the Pareto frontier across shared workloads. Select a workload to see absolute measurements. Higher throughput is to the right and lower P99 is toward the bottom.

[Results](https://nazozero.github.io/benchmarks/resp/#results) · [Methods](https://nazozero.github.io/benchmarks/resp/#methods) · [Workloads](https://nazozero.github.io/benchmarks/resp/#workloads) · [Evidence](https://nazozero.github.io/benchmarks/resp/#trust)

## Choose a run

| Goal | Command | Behavior |
| --- | --- | --- |
| Preview the eight-server matrix | `bash run-eight.sh --incremental` | Verifies history, previews reuse and lists any pending calibration. Starts no servers. |
| Measure pending scenarios | `bash run-eight.sh --incremental --run ./runs/batch-01` | Uses a new output directory. No two-hour cap. |
| Run the time-budgeted base matrix | `bash run-eight.sh ./runs/base-01` | Starts a fresh campaign. Stops if the full preset cannot fit the two-hour budget. |

### CPU scaling

Preview with `bash run-eight.sh --incremental --scaling`. Add `--run ./runs/scaling-01` only to start a new campaign. Use `RESP_ISOLATE_L3=1` when reproducing the L3-isolated fleet layout. Pass `--scaling` on each worker when using split assignments.

Each available tier (1, 4, 8, 16 and the machine limit, deduplicated) runs GET and SET at P1 and P16 with 128 connections, 64-byte values and 8,192 keys, plus MIX, READ95, INCR, HSET, ZADD and four-key MGET. Each supported case uses 12 three-second measurements and two separate A/A repeats. Only matching signed measurements are reused. With the original 16-vCPU layout, 14 of 40 cells per service can match, leaving 26 new cells. The preview lists otherwise compatible cells under `client_build_mismatch` after thread settings are known. Each cell checks its own timed client. Rebuilding memtier does not invalidate HSET or ZADD when their RESP driver and all other conditions match. The untimed setup helper must match by source. The seven original servers and nazo-state 0.2.2 used different client builds, so a shared build cannot reuse all 112 historical cells. A changed server, configuration or machine can also increase the pending count. This profile excludes persistence, large datasets, stability and vectors.

## Prepare a Linux host

Prefer an idle Linux host to reduce interference. Install Python 3.11+, OpenSSL 3, Git, readable procfs and sysfs, and cgroup CPU accounting. Incremental runs also need Rust 1.70+ and an executable temporary directory. Install [memtier_benchmark](https://github.com/redis/memtier_benchmark/tree/609d7a188b806ff00ac3472c7f8f486e74c72d00) and the selected servers from official releases or recommended builds.

The eight-server preset looks for these executables on `PATH`. Slashes separate alternatives.

```text
memtier_benchmark   nazo-state-server   redis-server    valkey-server
kevy / kevy-server  kividb              keydb-server    GarnetServer
dragonfly / dragonfly-x86_64 / dragonfly-aarch64
```

Use trusted foreground executables and disposable data directories. Keep production data and credentials off the test host.

## Preview and run

```bash
git clone https://github.com/nazozero/benchmarks.git
cd benchmarks/nazo-state
bash run-eight.sh --incremental
```

Check the preview before starting. The archived 48-vCPU configuration assigns 16 vCPUs to the server and 32 to the client. It has **19 base scenarios, 19 command scenarios and up to 6 working-set scenarios**. The incremental runner sizes the CPU pools from Linux affinity, SMT topology and cgroup limits. With 64 usable logical CPUs and two threads per core it assigns 24 to the server and 40 to the client. GET and MIX run at 1, 4, 8, 16 and 24 vCPUs. Other scenarios use the maximum. With all six dataset cases this gives 46 scenarios. The 128-connection memtier cases use 32 workers on this layout. A CPU pool is an affinity budget, not a worker count.

```bash
bash run-eight.sh --incremental --run ./runs/batch-01
python3 -m http.server 8000 --bind 127.0.0.1 --directory ./runs/batch-01/site
```

Open [the local report](http://127.0.0.1:8000/resp/). Serve only `site/`. Keep `raw/` private. Neither command uploads results to GitHub.

### How reuse works

- The runner verifies the published archive and the last verified run in the output parent directory. Preview uses the current directory for local history. Use `--previous PATH` to select a completed run explicitly.
- New incremental runs repeat each service once per scenario in each half of the 12 rounds. The analysis page and CSV show the symmetric throughput and P99 differences. These repeats do not affect scores.
- For two matching hosts, preview with `bash run-eight.sh --incremental --split assignments` on a machine with all binaries. Copy the two generated manifests to their respective hosts and run `python3 -B auto.py --incremental --services assignments/services-1.json --run run-1` (use 2 on host two). The split estimates costs from archive timings and pending cases, assuming a full refresh for uncalibrated services and 6 extra seconds per GiB per large window. Use the same history and client builds. Each host runs only its assigned services.
- Reuse requires a complete 12-round scenario with matching server binary, launch arguments, environment, client and workload. Changing only the nazo-state binary schedules all its scenarios again. Other matching servers keep their results.
- GET, MIX (95% reads) and HOT (Zipf, s=1) each compare small and large keyspaces with 1 KiB values at the maximum CPU tier. The preview reports payload sizes in bytes or a skip reason. The 1 GiB target scales with server L3 and available memory. Budget extra time for loading and verifying every key in each window.
- The base matrix uses memtier. The queue cycle scores LPUSH and RPOP together and receives one weight. The 19 additional scenarios use a RESP2 client that checks each reply. Unsupported commands are listed separately. Only shared scenarios enter the composite.

### Automatic server thread calibration

Redis and Valkey tune I/O threads. KeyDB tunes server workers. Other presets keep their existing core allocation or native scheduler. In custom argument arrays use `{threads}` to opt in, or `{cores}` for the allocated vCPU count.

For each tier the runner measures pipelined GET and mixed reads/writes twice per candidate, reversing the order on the second pass. It maximizes the geometric mean of the two median rates, breaking ties in favor of fewer threads. Calibration never contributes to the scores. The selected setting applies to every workload at that tier. Preview lists candidates when calibration is pending. A matching signed calibration is reused. Changing the effective thread setting invalidates only the affected service and tier.

## Read the chart

One shared, valid workload is enough to display the observed frontier. The chart shows how many workloads are included. Statistical tests and their coverage targets do not remove measurements from this view.

Estimated core equivalents divide server process CPU seconds by measured request seconds, excluding the client exit delay from the denominator. Server CPU expresses that estimate as a percentage of allocated vCPUs. The process counter includes some setup and cleanup, so estimates can slightly exceed 100%. The chart uses measured throughput directly.

New runs flag client utilization **above 95%**. Exactly 95% is within the threshold. The base runner prefers a shared calibration setting within that limit. If none qualifies, it still measures the best available setting. Utilization alone cannot establish peak server throughput.

## Select other servers

Both commands preview the plan. Add `--run NEW_DIRECTORY` to execute one.

```bash
python3 -B auto.py --incremental --preset redis valkey
python3 -B auto.py --incremental --services services.json
```

Example `services.json` using one preset and a custom executable with a required `{port}` placeholder.

```json
{
  "reference": "redis",
  "candidate": ["/opt/example/server", "--bind", "127.0.0.1", "--port", "{port}", "--threads", "{cores}", "--dir", "{dir}"]
}
```

## Verify the published results

From this directory on Linux, use fresh destination directories. No database or load generator is required.

```bash
git clone --depth 1 --branch gh-pages https://github.com/nazozero/benchmarks.git ../gh-pages
python3 -B pages.py ../gh-pages ../verified-site
```

The verifier checks signatures, both RFC 3161 timestamps and file digests, then recomputes measurements. Online runs send SHA-256 digests and timestamp protocol metadata to FreeTSA. Missing timestamps block publication. Quality notes and paired statistical tests are separate from publication.

[Detailed protocol (中文)](PROTOCOL.zh-CN.md) · [Correctness tests (中文)](correctness/README.md) · [Embedded acceptance](acceptance/README.md)

## Vector retrieval

Use an isolated loopback server. Run `python -m correctness.vector check check.json` for VSIM, FT and IDX checks. Use `python -m correctness.vector bench run.json --api ft --port 6379` for a single-connection P1 synthetic cosine baseline. Pick one API per engine before measuring, with identical resource budgets. The default uses 1,000 normalized FP32 vectors, 128 dimensions, 100 queries, K=10 and 12 rounds. Each round must reach 95% recall. Results below that target are retained. Report recall alongside QPS and P50/P95/P99. This does not measure saturation.

Run `python -m correctness.vector review a.json b.json` to regenerate exact neighbors and check raw results, timings and compatible workload settings. This checks consistency only. Machine equivalence, signed provenance and Pages publication are outside this standalone command.

## Automated Linux correctness

On a disposable Debian 12 x86-64 runner with root access, run `bash run-correctness.sh runs/check01` from this directory. The script installs build dependencies, obtains official distributions, starts private loopback services and signs an eight-server comparison. Negative cases, timing, process recovery, explicit synchronization and TLS are part of the same matrix. Filter by `negative.`, `blocking.` or `storage.` to inspect individual outcomes. The launcher uses a private OpenSSL 3.5.10 client when the system lacks hybrid groups. The public suite includes scripting and excludes private and deprecated commands. Use `--prepare-only` to provision without running tests or `--preset redis valkey` for a subset. No Docker daemon is used. The Valkey bundle uses the official image libraries in a private directory with a relocated ELF interpreter. Garnet uses its matching .NET runtime and RandomAccess storage. The nazo-state server is built from main with all features through the upstream PGO entry point. The first resolution is cached under `${XDG_CACHE_HOME:-$HOME/.cache}/resp-official`. Set a fresh XDG_CACHE_HOME to resolve new versions. Installation failures stop the comparison and are never reported as unsupported commands.

## Million-vector high-recall track

On an isolated Linux host, `bash run-vectors.sh --high-recall ./high01` starts only the [high-recall campaign](VECTOR_HIGH.md). It uses nazo-state, Redis, KiviDB, Dragonfly and Kevy. The targets are 95%, 99% and 99.9% Recall@10. Reuse the directory to resume. Review locally with `python3 -B vector_high.py review ./high01` and the original dataset.

Valkey and Garnet were dropped from vector performance testing because their index builds were too slow for the run budget. Historical vector measurements for both have been removed from the current report and downloads. Other performance and correctness tracks retain their evidence.

## Linux vector matrix

On an isolated Linux host with Python 3.11+, venv and OpenSSL 3, run `bash run-vectors.sh ./run01` to start a real campaign. Repeat with the same directory to resume. The five vector presets are provisioned by default. The launcher installs Python dependencies in a private environment and prepares a Rust compiler if needed. Offline runs require a local compiler. Optional `--services` JSON maps labels to presets, custom foreground loopback argv with {port}, or pinned standalone executables with preset, HTTPS url and sha256. Custom commands supply their own modules and runtime.

The default dataset is [ANN-Benchmarks GloVe 100 angular](https://github.com/erikbern/ann-benchmarks). Use --data for an angular HDF5 train/test split. The driver computes exhaustive cosine neighbors for 512 queries. Use the first 128 to calibrate default and EF 16/64/256 at 90/95/99% recall, then 384 disjoint evaluation queries repeated eight times per round. Each supported setting runs four rounds on each of three independent builds. A/A repeats after rounds 3 and 9 use identical query orders and stay outside the 12 measured rounds. Resume reuses signed complete builds. Partial builds start over. CPU pools are disjoint, with 1/4/8/16/max server tiers and up to 32 client processes. The 95% bootstrap intervals resample whole builds and describe within-run variability. Build time is the median of three runs including ingestion, index cardinality and sampled visibility checks. The largest tier adds five minutes of single-client stability and process recovery when an always preset exists.

Protocol v3 uses one Rust writer per build. It preserves FP32 bytes and input order, sends batches of up to 64 on one connection, and requires one integer 1 per row and a final PONG. Only writes are pipelined. Each query connection waits for a full reply before sending the next request. Request encoding stays outside timing. The driver checks every neighbor ID, rejects duplicates and validates cosine ordering in FP64 blocks. Signed gzip JSON Lines evidence retains all three calibrations, per-query results and timings by server and CPU tier. The reviewer also accepts v2 archives.

FreeTSA receives digests only. Never publish the private run directory. With the original dataset and Python dependencies, run `python3 vector_run.py review ./run01 --export ../website/resp/vector` to stage verified public files. Offline runs cannot be exported.
