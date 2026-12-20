# Embedded and recovery acceptance

Migrated from nazozero/nazo-state at e4eec39f. Keep sibling checkouts named
`benchmarks` and `nazo-state`. Run the commands below in `benchmarks/nazo-state`.
Nazo-State enables its defaults plus persistence, JSON and Search. For reference servers pass --redis-module-dir and --valkey-module-dir to plan when the official bundles are outside system directories. Module hashes are frozen along with the executable.
Archived receipts describe the original tree only. Do not rank embedded and TCP results together.

This directory is the active, reproducible acceptance interface for the final
production source in `../../../nazo-state/crates/nazo-state/src`. It keeps the reviewed measurement paths from F10,
U9 and the independent CNB experiment, removes their alternative engines, and
compiles the official competitors with the current production crate. A new
binary and campaign have new identities. Historical F8/F9 measurements remain
historical measurements.

**Current status: formal performance and cross-engine crash acceptance are
pending.** The functional checks in `VALIDATION.json` establish that these
programs and rejection checks run. They do not establish superior performance,
physical isolation, an SLO, or equivalent crash behavior for every competitor.

## Fixed inputs

| Component | Fixed input |
|---|---|
| Nazo-State | Root production source, manifests and Rust toolchain; SHA256s captured before and after build |
| Rust | Exactly 1.100.0, edition 2024, release, ThinLTO, one codegen unit, default target instruction set |
| Official Kevy Embedded | `=7.0.0`, upstream `e756b61f68c90f889757914eed4ebe608e1ea0dd`, all upstream default features enabled; crate checksum in Cargo.lock and versions.json |
| Redis | 8.12.0, `215f2e33da9dfb2e0783cdd3a7acd29f8f6e9dd2`, default allocator, `BUILD_TLS=no` |
| Valkey | 9.2.1, `d1a551720f5feb1a2ff5b9a7b5e22520ae77eeef`, default allocator, `BUILD_TLS=no` |

[versions.json](versions.json) is the machine-readable pin. Every server's actual
version and binary SHA are also recorded. Formal plans require a clean-source
build receipt from `build_references.py`. The local smoke may use an existing
version-matched binary, explicitly without promoting that to source provenance.
[SOURCE_ORIGINS.json](SOURCE_ORIGINS.json) binds the inherited input bytes.
`Cargo.lock` pins all Rust transitive packages; there is no private Kevy routing
patch, ExactVec implementation, hash replacement, or copied production store.

The build rejects Cargo/Rust compiler overrides and effective Cargo config files
rather than silently accepting a different compiler, target or profile. Use a
clean environment with the desired toolchain and a dependency cache. The build validates each registry archive against Cargo.lock, every extracted
source file against that archive, and rejects extra source files. It performs
metadata resolution in the same repository directory as compilation. The build
receipt includes actual rustc/cargo binary identities and all active source and
orchestration inputs. The runner verifies those and the executables before and
after every complete job. Do not edit source or tools during a campaign.

## Meaning of each measurement

| Layer | Tool | Boundary and output |
|---|---|---|
| Closed-loop work/capacity | `acceptance-closed`, throughput pass | No per-operation timestamp or histogram update; deadline checked every 64 loop iterations. Wall extends through the last operation and in-flight maintenance. Process, worker and external-server CPU use their recorded scopes. |
| Sampled/full API wall | Same binary, separate sampled / latency pass | Independent one-in-16 random block selection, or every operation. Includes adapter, allocation, lock wait, replacement destruction and possible descheduling. Aggregate and read/write HDRs each carry their own counts and distributions. |
| Observer intervention | `acceptance-observer` | #62's same-process, resident Store/salt, persistent pinned workers, fixed work and four balanced mode orders: none / double clock / sample / full. Every phase owns its wall, CPU and samples. It retains separate const-mode code generation and sampled-only selector work, so its effect is the complete intervention, not a portable clock cost. |
| Planned arrival response | `acceptance-open` | U9's worker-paced absolute due time to adapter completion; all requests drain, warmup debt remains, aggregate/read/write and per-second HDRs remain. There is no independent producer or real enqueue event. This is scheduled response, not real client end-to-end queue measurement. |
| Real end-to-end or engine-internal cause | Separate diagnostic capture | Actual emit/enqueue/dequeue and completion, or identified internal stage/lock and same-clock TID events, are required. The suite does not invent them from API wall or FIFO area. |

Closed-loop latency histograms are bounded and touched before each measured
phase. Exceeding the bound fails the attempt; it does not grow the histogram in
timing. Open-loop keeps the inherited bounded histogram protocol and now exports
its recorded buckets for independent recomputation. Its instrumentation remains
part of that mode. Empty populations have null quantiles. P99.9 requires at
least 100,000 observations **in its own role/window**, a count gate rather than an
independence guarantee. The validator recomputes quantiles and role unions from
recorded buckets. No tail from an instrumented pass is assigned to the untimed
pass, and neither noop nor clock quantiles are subtracted.

### CPU and memory

Closed-loop CPU is captured before releasing workers and after all measurement
workers plus in-flight maintenance return, before merging HDRs or running the
final oracle. The process CPU raw endpoints and independent wall window remain
in the record. Worker CPU is a separate execution scope. External server CPU
uses `/proc/PID/stat` ticks, with its coarser resolution; both server and client
CPU appear separately and their sum is the deployment CPU/op. Different
transport paths prevent treating a Redis/Valkey deployment difference as the
same amount of engine algorithm work.

The same **total** process-tree CPU allowlist is applied to embedded jobs and to
clients plus servers. It must have at least four worker CPUs and one common
housekeeping CPU for formal panels. Open-loop and observer workers are individually
pinned; closed-loop workers inherit the process allowlist. These are different
placement contracts and are not averaged. Pinning a guest logical CPU does not
prove physical exclusivity; supply core/SMT/NUMA and host-allocation evidence.

RSS/PSS includes generator data, workers, runtime and histograms. Closed-loop
captures process start, generator-only, populated, measurement endpoints and
100 ms sampled peaks; server and simultaneous client-plus-server samples are
reported separately. These are sampled peaks, not a proof of instantaneous
maxima or exact allocator ownership. Open-loop records pre/post endpoints and
lifetime VmHWM separately. Never subtract peaks taken at different times or
report VmHWM as a measurement-only peak. The size panel supplies 4 KiB values,
while root lifecycle/capacity tests cover ownership and deletion semantics.

The open process CPU qualification remains strict: no warmup backlog and a
snapshot no more than 1 ms late. Ineligible CPU stays in raw data and is removed
only from qualified comparisons, never silently changed to zero. Missing
server CPU or required RSS/PSS fails the data check. Thread cohort CPU remains
available with its distinct definition, without pretending to measure external
server work.

The environment receipt records namespace-visible cgroup ancestors, CPU quota,
shares, affinity, topology, pressure, projected `/proc/stat`, clock brackets and
boot identity. Inaccessible ancestors/host scheduling remain unknown. PMU and
scheduler tracing are optional for ranking observations, but actual nonzero,
correctly identified and covered events are mandatory for claims about hardware
cycles, cache costs or the cause of a pause. Successful tool exit is insufficient.

## Common operation contracts

Default keys are 16 bytes, payloads 64 bytes, and 65,536 populated memory keys;
1 and 4 callers are primary controls. Nazo retains randomized safe hashing and
native owners. Kevy retains its official hash, whose adversarial collision
contract differs. That difference is explicit rather than removed to obtain
an attractive rank.

| Workload | Shared successful operation |
|---|---|
| read / miss | Borrowed hit fingerprint / required miss; every run also checks the complete final dataset; the verify pass checks full read payloads |
| changing_write | Worker-owned keys, alternating distinguishable values; warmup parity included; allocation and synchronous replaced-owner Drop charged |
| mixed20 / mixed50 | Independent role stream; writes replace with version one; role HDRs reported separately |
| ttl_read | Safely-live deadlines and active maintenance for every engine; not a nanosecond TTL precision equivalence claim |
| churn | GETDEL followed by TTL SET, one pair per reported operation; it is not an atomic pair |
| tx2 | Successful prevalidated integer +1/-1; Nazo locks affected shards, official Kevy uses `atomic_all_shards` (or `atomic` at one shard), servers pipeline MULTI, two INCRBY commands and EXEC, checking both results; exact per-key final delta, not just conservation |

Transaction failure, arbitrary user callback, raw native non-Clone ownership,
exact TTL boundaries and lifecycle guarantees are checked in the production
correctness suite; they are not artificially made equivalent to server APIs.
The tuning panel includes official single-shard Kevy as a strong transaction
control. Every default result remains visible alongside tuned results. Pipeline
32 is a separately labelled server batch: its latency is complete-batch latency,
never divided by depth. No durable multi-key transaction comparison is allowed
by the CLI because equivalent cross-engine crash atomicity is not established.

### Persistence and recovery

The durable performance panel uses successful single-key true-changing writes,
64 B and 4 KiB values, 1/4 callers and 1,024 keys. Nazo Sync, Kevy Always, and
server AOF `appendfsync always` / `no-appendfsync-on-rewrite no` are configured;
automatic rewrite is disabled consistently for this append-only panel. Effective
server settings and clean-reopen full payload checks are retained. This verifies
configured synchronous success and clean reopen, not I/O-error publication or
physical power loss equivalence.

For durability comparisons across engines, keep an independent
ACK ledger outside each killed child, use sequence-distinguishable payloads,
SIGKILL at preregistered ACK counts, reopen under the same settings and verify
every acknowledged key/version. An unacknowledged completed operation may also
be present; an acknowledged value may not disappear. Root corruption, partial
WAL, concurrent checkpoint, EIO/ENOSPC and panic tests remain additional gates.
Record filesystem, mount options, storage device/cache and sync behavior.
Physical power interruption requires separate qualified equipment. The suite
keeps this gate pending and never infers it from a benchmark exit code.

## Reproducible commands

Use new output directories. The tool never replaces an attempt or retries a
failed ID. A resumed plan skips only fully recorded, checksum-matching successes;
a missing receipt or failed process stops the campaign. Every complete
setup→measurement→verification→teardown holds the existing shared timing lock,
then releases it before the next process. No automatic full matrix runs on
`build`, `plan`, or a normal `cargo test`.

```bash
cargo +1.100.0 test --locked --manifest-path acceptance/Cargo.toml
python3 -m unittest discover -s acceptance -p 'test_*.py'

python3 acceptance/build_references.py --output /absolute/new/references
python3 acceptance/accept.py build --target-dir /absolute/new/acceptance-build

python3 acceptance/accept.py plan \
  --suite core --cpus 0,2,4,6,8 \
  --build /absolute/new/acceptance-build/acceptance-build.json \
  --reference-build /absolute/new/references/reference-build.json \
  --redis /absolute/new/references/redis-source/src/redis-server \
  --valkey /absolute/new/references/valkey-source/src/valkey-server \
  --output /absolute/new/campaign-core
python3 acceptance/accept.py run --plan /absolute/new/campaign-core/plan.json
python3 acceptance/verify.py --plan /absolute/new/campaign-core/plan.json \
  --output /absolute/new/campaign-core/audit.json
```

Replace the example CPU IDs with four distinct allocated physical worker cores
and a housekeeping CPU confirmed by the actual host receipt; do not blindly copy
the old CNB 144–151 map. A `smoke` plan uses 41 tiny functional cases and no
performance acceptance. Its existing-server arguments are the same, but it does
not require `--reference-build`. Its source/binary identity and raw outputs are
still retained. For dependency-cache use, `build --offline` is available.

| Panel | Default jobs | Purpose |
|---|---:|---|
| core | 640 | 8 workloads × 4 engines × 1/4 callers × throughput/sample × 5 independent repetitions |
| size | 120 | read/changing_write/mixed50, 4 KiB values, 4 callers, both passes and 5 repetitions |
| tuning | 80 | 64/1024 shard read and 1/64 shard tx2 for both official embedded engines |
| pipeline | 120 | Server I/O 1/4 and pipeline 1/32; equal total CPU budget; batch contract retained |
| durable | 160 | 64 B/4 KiB, 1/4 callers, throughput/full latency, five repetitions; 90 s full-latency exposures |
| open | 150 | read/mixed20/mixed50 at absolute 15k/s and 60k/s, four engines plus noop, five repetitions |
| observer | 4 processes / 32 phases | Fixed-work same-process four-mode #62 diagnostic, 16,777,216 reads per phase |

Panels are finite and separately invoked; inspect plan.json before execution.
The default primary time window is 5 s plus 1 s warmup; scheduled response is
10 s plus 1 s. Low-rate roles and slow durable runs can still miss the P99.9
count gate. Report that limitation. If a longer exposure is necessary, register
an explicitly separate plan before observing its results; do not replace old
runs or extend them until the rank looks favorable. Supplied default rates are
legacy anchors, not a capacity or application SLO. A future real-end-to-end
service experiment requires an independently specified producer/admission API.

### Executable acknowledged-write crash gate

`acceptance-crash` and `crash.py` reuse F8's independently reviewed process-crash
witness. Default cases are four official engines at ACK cutoffs 17, 257 and 4097.
The controller drains every complete buffered ACK after SIGKILL, stores each
key's last acknowledged sequence, then verifies each recovered value in full.
It permits a later unacknowledged complete value only up to global ACK_count + 1
(the single serial in-flight write), and rejects phantom future versions or an acknowledged
value that is absent, stale, truncated, corrupt or belongs to another key. No
clean shutdown or final explicit sync occurs before the recorded kill.

```bash
python3 acceptance/crash.py \
  --build /absolute/new/acceptance-build/acceptance-build.json \
  --binary /absolute/new/acceptance-build/release/acceptance-crash \
  --reference-build /absolute/new/references/reference-build.json \
  --redis /absolute/new/references/redis-source/src/redis-server \
  --valkey /absolute/new/references/valkey-source/src/valkey-server \
  --data-root /absolute/qualified-storage/crash-data \
  --out /absolute/new/crash-acceptance
```

It uses the shared lock per complete case, binds source/helper/server identities,
and retains failures and unrun case counts. `--smoke` selects one Nazo ACK17
functional case and records `functional_only=true`; it does not close the
cross-engine gate. Existing-server builds are permitted only for this subset.
The default twelve cases stay pending until independently executed on the
candidate and target filesystem. Neither those cases nor the original F8
results prove real physical power failure behavior.

For the observer's one-process functional check, use `plan --suite observer-smoke`
with the same build receipt and CPU arguments, then `run` and `verify`. This
executes one balanced block, eight phases, and checks operation/sample counts.
The complete four-block observer campaign remains separate.

### Retained functional evidence

`validation/functional-evidence.tar.gz` retains the complete small functional
campaigns, their original plan/receipt bytes, build identities, final tool-check
logs and independent rejection-review results. `VALIDATION.json` records the
archive SHA, final executable identities, and every source difference between
those historical functional attempts and the final tooling. The 41-case run's
closed/open ELFs match the final ELFs; its older orchestration identity is still
preserved. The observer and crash functional runs also used the final ELFs.
Neither a smoke's timing fields nor an offline recheck supplies performance
acceptance or a new measured campaign.

On another machine, extract the archive into a new directory and use the
explicit location override. It changes only where raw files are read; the
original plan SHA, receipt row, and artifact SHA checks remain intact.

```bash
mkdir /absolute/new/functional-evidence
tar -xzf acceptance/validation/functional-evidence.tar.gz \
  -C /absolute/new/functional-evidence
python3 acceptance/verify.py \
  --plan /absolute/new/functional-evidence/acceptance-smoke-01/plan.json \
  --runs-root /absolute/new/functional-evidence/acceptance-smoke-01/runs \
  --output /absolute/new/functional-evidence/rechecked-smoke.json
```

Use the same command with `acceptance-observer-smoke-01` for the eight-phase
functional observer record. The crash record contains its full ACK stream,
per-key ledger, recovery output, configuration, controller and build receipts;
its `functional_only=true` remains part of that evidence.

## Interpreting benchmark results

[criteria.json](criteria.json) fixes correctness requirements, sample gates,
engineering regression margins and the stronger margins for a "significantly
superior" claim. They are prospective thresholds, not confidence intervals or
measured outcomes. Ratios are formed within each independent repetition and then
summarized with every adverse repeat. Never average modes, CPU models, byte/native
semantics or official/private references together. A median near 1.00 remains
inconclusive at the unproven physical boundary.

The offline verifier emits raw rows, per-repeat ratios and median/min/max/count.
It rejects bad schemas, mismatched plans, missing artifacts, false oracles,
invalid role/sample populations, unqualified P99.9 fields and inconsistent
CPU/HDR arithmetic. It always leaves the final production verdict to the
independent audit; `data_valid=true` is data integrity, not production approval.
Hardware allocation, source receipts, crash qualification and unresolved review
findings remain explicit gates. Preserve the exact plan, build receipt, raw
stdout/stderr, recorded HDRs, failed attempts and environment receipts before
summaries. Publish only compact complete tables plus their evidence archive
hash; keep raw archives externally available rather than putting huge vectors
back into the source tree.

The governing evidence is [#62](https://github.com/nazozero/nazo-state/issues/62),
[F's stop decision](https://github.com/nazozero/nazo-state/issues/42#issuecomment-7270666353)
and [U12](https://github.com/nazozero/nazo-state/issues/51#issuecomment-7270851647).
F9 official-read CPU ratios 1.009889 in the main CNB panel and 1.166719 in its
same-process control remain separate observations. The 21.363 ms selected
onset is before the current API; FIFO carries it forward. It is not a measured
engine-lock cause, and the selected largest retained onset is not necessarily
the globally earliest event. Use U12's full-prehistory/first-onset contract for
new traces, with OS TID and absolute monotonic anchors before attempting a
scheduler join. Before changing the engine, reproduce the bottleneck and isolate it with a control run.
