//! Fixed-arrival, fully drained whole-API benchmark. Never reset a late schedule.
#![recursion_limit = "256"]
#[allow(dead_code)]
mod resp;

use hdrhistogram::Histogram;
use kevy_embedded::{AppendFsync, Config as KevyConfig};
use nazo_state::{ByteStore, Change, DurableStore};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::hint::black_box;
use std::io::{BufWriter, Write};
use std::path::PathBuf;
use std::sync::{Arc, Barrier, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

type Key = [u8; 16];
type Result<T> = std::result::Result<T, String>;
fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}
fn optional<T: std::str::FromStr>(s: &str) -> Result<Option<T>>
where
    T::Err: std::fmt::Display,
{
    if s.is_empty() {
        Ok(None)
    } else {
        s.parse().map(Some).map_err(err)
    }
}

#[derive(Clone, Debug)]
struct Config {
    engine: String,
    work: String,
    keys: usize,
    shards: usize,
    workers: usize,
    readers: usize,
    rate: u64,
    duration_ms: u64,
    warmup_ms: u64,
    value_bytes: usize,
    hot_percent: u64,
    spin_ns: u64,
    late_ns: u64,
    checkpoint_ms: u64,
    maintenance_ms: u64,
    ttl_ms: u64,
    dir: PathBuf,
    address: String,
    server_pid: Option<u32>,
    worker_cpus: Vec<usize>,
    background_cpu: Option<usize>,
    seed: u64,
    trace_file: Option<PathBuf>,
    trace_cpu: u8,
    trace_max_records: u64,
}

impl Config {
    fn parse() -> Result<Self> {
        let args: Vec<_> = std::env::args().skip(1).collect();
        if args.len() % 2 != 0 {
            return Err("every --option requires a value; see HARNESS.md".into());
        }
        let mut map: BTreeMap<String, String> = args
            .as_chunks::<2>()
            .0
            .iter()
            .map(|v| (v[0].clone(), v[1].clone()))
            .collect();
        let mut get = |key: &str, default: &str| map.remove(key).unwrap_or_else(|| default.into());
        macro_rules! n {
            ($key:literal,$default:literal) => {
                get($key, $default)
                    .parse()
                    .map_err(|_| format!("invalid {}", $key))?
            };
        }
        let c = Self {
            engine: get("--engine", "nazo"),
            work: get("--work", "mixed20"),
            keys: n!("--keys", "65536"),
            shards: n!("--shards", "256"),
            workers: n!("--workers", "4"),
            readers: n!("--readers", "0"),
            rate: n!("--rate", "100000"),
            duration_ms: n!("--duration-ms", "5000"),
            warmup_ms: n!("--warmup-ms", "1000"),
            value_bytes: n!("--value-bytes", "64"),
            hot_percent: n!("--hot-percent", "0"),
            spin_ns: n!("--spin-ns", "0"),
            late_ns: n!("--late-ns", "1000000"),
            checkpoint_ms: n!("--checkpoint-ms", "0"),
            maintenance_ms: n!("--maintenance-ms", "0"),
            ttl_ms: n!("--ttl-ms", "60000"),
            dir: get("--durable-dir", "tail-bench-data").into(),
            address: get("--address", "127.0.0.1:6379"),
            server_pid: optional(&get("--server-pid", ""))?,
            worker_cpus: get("--worker-cpus", "")
                .split(',')
                .filter(|s| !s.is_empty())
                .map(|s| s.parse().map_err(err))
                .collect::<Result<_>>()?,
            background_cpu: optional(&get("--background-cpu", ""))?,
            seed: n!("--seed", "5573589319906701683"),
            trace_file: optional(&get("--trace-file", ""))?,
            trace_cpu: n!("--trace-cpu", "0"),
            trace_max_records: n!("--trace-max-records", "500000"),
        };
        if !map.is_empty() {
            return Err(format!("unknown options: {:?}", map.keys()));
        }
        if c.keys == 0
            || c.workers == 0
            || c.rate == 0
            || c.duration_ms == 0
            || c.value_bytes < 16
            || c.hot_percent > 100
            || !c.shards.is_power_of_two()
        {
            return Err("positive keys/workers/rate/duration, >=16 byte values, <=100 hot percent, power-of-two shards required".into());
        }
        if !c.worker_cpus.is_empty() && c.worker_cpus.len() != c.workers {
            return Err("--worker-cpus must specify exactly one CPU per worker".into());
        }
        if !matches!(
            c.work.as_str(),
            "read" | "mixed20" | "mixed50" | "write" | "ttlread" | "split" | "tx20"
        ) {
            return Err("work: read|mixed20|mixed50|write|ttlread|split|tx20".into());
        }
        if c.work == "tx20" && (c.engine != "nazo" || c.keys < 2) {
            return Err("tx20 requires --engine nazo and at least two distinct keys".into());
        }
        if c.checkpoint_ms != 0 && c.engine != "nazo-durable" {
            return Err("checkpoint only supported for nazo-durable".into());
        }
        if c.work == "split" && (c.readers == 0 || c.readers >= c.workers) {
            return Err("split work requires 0 < --readers < --workers".into());
        }
        if c.work != "split" && c.readers != 0 {
            return Err("--readers only valid with --work split".into());
        }
        if c.trace_cpu > 1 || (c.trace_cpu != 0 && c.trace_file.is_none()) {
            return Err("--trace-cpu must be 0 or 1; 1 requires --trace-file".into());
        }
        Ok(c)
    }
    fn value(&self) -> Value {
        json!({"engine":self.engine,"work":self.work,"keys":self.keys,"shards":self.shards,
            "workers":self.workers,"reader_workers":self.readers,"rate":self.rate,"duration_ms":self.duration_ms,"warmup_ms":self.warmup_ms,
            "value_bytes":self.value_bytes,"hot_percent":self.hot_percent,"spin_ns":self.spin_ns,
            "late_threshold_ns":self.late_ns,"checkpoint_ms":self.checkpoint_ms,"maintenance_ms":self.maintenance_ms,
            "ttl_ms":self.ttl_ms,"durable_dir":self.dir,"address":self.address,"server_pid":self.server_pid,
            "worker_cpus":self.worker_cpus,"background_cpu":self.background_cpu,"seed":self.seed,
            "trace_file":self.trace_file,"trace_cpu":self.trace_cpu,"trace_max_records":self.trace_max_records})
    }
    fn write(&self, random: u64) -> bool {
        random % 100
            < match self.work.as_str() {
                "write" => 100,
                "mixed20" | "tx20" => 20,
                "mixed50" => 50,
                _ => 0,
            }
    }
}

struct Data {
    keys: Vec<Key>,
    values: Vec<Vec<u8>>,
}
impl Data {
    fn new(c: &Config) -> Self {
        let mut keys = Vec::with_capacity(c.keys);
        let mut values = Vec::with_capacity(c.keys);
        for i in 0..c.keys {
            let mut key = [0; 16];
            key[..8].copy_from_slice(&c.seed.to_le_bytes());
            key[8..].copy_from_slice(&(i as u64).to_le_bytes());
            let value: Vec<_> = (0..c.value_bytes)
                .map(|j| mix((i as u64).wrapping_add(c.seed).wrapping_add(j as u64)) as u8)
                .collect();
            keys.push(key);
            values.push(value);
        }
        Self { keys, values }
    }
}
fn mix(mut v: u64) -> u64 {
    v = v.wrapping_add(0x9e3779b97f4a7c15);
    v = (v ^ (v >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    v = (v ^ (v >> 27)).wrapping_mul(0x94d049bb133111eb);
    v ^ (v >> 31)
}

#[expect(
    clippy::large_enum_variant,
    reason = "Keep the benchmark backend inline without an extra allocation or indirection"
)]
enum Engine {
    Noop,
    Nazo(ByteStore),
    Durable(DurableStore),
    Kevy(kevy_embedded::Store),
    Resp(String),
}
impl Engine {
    fn new(c: &Config, d: &Data) -> Result<Self> {
        let durable = matches!(c.engine.as_str(), "nazo-durable" | "kevy-durable");
        if durable {
            if c.dir.exists() && std::fs::read_dir(&c.dir).map_err(err)?.next().is_some() {
                return Err("durable benchmark directory must be empty".into());
            }
            std::fs::create_dir_all(&c.dir).map_err(err)?;
        }
        let engine = match c.engine.as_str() {
            "noop" => Self::Noop,
            "nazo" => Self::Nazo(ByteStore::new(c.shards)),
            "nazo-durable" => {
                Self::Durable(DurableStore::open_with_shards(&c.dir, c.shards).map_err(err)?)
            }
            "kevy" | "kevy-durable" => {
                let mut k = KevyConfig::default()
                    .with_shards(c.shards)
                    .with_max_memory(0)
                    .with_ttl_reaper_manual();
                if durable {
                    k = k
                        .with_persist(&c.dir)
                        .with_appendfsync(AppendFsync::Always)
                        .with_auto_aof_rewrite(0, 64 << 20);
                }
                Self::Kevy(kevy_embedded::Store::open(k).map_err(err)?)
            }
            "redis" | "valkey" => Self::Resp(c.address.clone()),
            _ => {
                return Err("engine: noop|nazo|nazo-durable|kevy|kevy-durable|redis|valkey".into());
            }
        };
        let mut client = match &engine {
            Self::Resp(a) => Some(resp::Client::connect(a).map_err(err)?),
            _ => None,
        };
        let deadline =
            (c.work == "ttlread").then(|| Instant::now() + Duration::from_millis(c.ttl_ms));
        let ttl = c.ttl_ms.to_string();
        for (key, value) in d.keys.iter().zip(&d.values) {
            match &engine {
                Self::Noop => (),

                Self::Nazo(s) => {
                    if let Some(t) = deadline {
                        s.put(key, value, Some(t)).map_err(err)?;
                    } else {
                        s.set(key, value);
                    }
                }
                Self::Durable(s) => {
                    if let Some(t) = deadline {
                        s.insert_until(key.to_vec(), value.clone(), t)
                            .map_err(err)?;
                    } else {
                        s.insert(key.to_vec(), value.clone()).map_err(err)?;
                    }
                }
                Self::Kevy(s) => {
                    if deadline.is_some() {
                        s.set_with_ttl(key, value, Duration::from_millis(c.ttl_ms))
                            .map_err(err)?;
                    } else {
                        s.set(key, value).map_err(err)?;
                    }
                }
                Self::Resp(_) => {
                    let args: Vec<&[u8]> = if deadline.is_some() {
                        vec![b"SET", key, value, b"PX", ttl.as_bytes()]
                    } else {
                        vec![b"SET", key, value]
                    };
                    if client.as_mut().unwrap().execute(&args).map_err(err)?
                        != resp::Reply::Simple(b"OK")
                    {
                        return Err("SET setup failed".into());
                    }
                }
            }
        }
        Ok(engine)
    }
    fn apply(
        &self,
        client: &mut Option<resp::Client>,
        key: &Key,
        expected: &[u8],
        write: bool,
    ) -> Result<()> {
        if write {
            match self {
                Self::Noop => {
                    black_box(expected);
                }

                Self::Nazo(s) => {
                    s.set(key, expected);
                }
                Self::Durable(s) => {
                    drop(s.insert(key.to_vec(), expected.to_vec()).map_err(err)?);
                }
                Self::Kevy(s) => {
                    s.set(key, expected).map_err(err)?;
                }
                Self::Resp(_) => {
                    if client
                        .as_mut()
                        .unwrap()
                        .execute(&[b"SET", key, expected])
                        .map_err(err)?
                        != resp::Reply::Simple(b"OK")
                    {
                        return Err("SET failed".into());
                    }
                }
            }
        } else {
            let valid = match self {
                Self::Noop => black_box(expected) == expected,
                Self::Nazo(s) => s.read(key, |v| v == Some(expected)),
                Self::Durable(s) => s.read(key, |v| v == Some(expected)).map_err(err)?,
                Self::Kevy(s) => s.get_with(key, |v| v == Some(expected)).map_err(err)?,
                Self::Resp(_) => {
                    client
                        .as_mut()
                        .unwrap()
                        .execute(&[b"GET", key])
                        .map_err(err)?
                        == resp::Reply::Bulk(expected)
                }
            };
            if !valid {
                return Err("missing or wrong full payload".into());
            }
        }
        Ok(())
    }
    fn checkpoint(&self) -> Result<()> {
        match self {
            Self::Durable(s) => s.checkpoint().map_err(err),
            _ => Err("unsupported checkpoint".into()),
        }
    }
    fn apply_pair(&self, keys: [&Key; 2], expected: [&[u8]; 2]) -> Result<()> {
        let Self::Nazo(store) = self else {
            return Err("two-key transaction diagnostic requires native nazo".into());
        };
        // Owned payload construction occurs before transaction locking, matching
        // the placement of expected.to_vec() before ordinary Store::insert.
        let [left, right] = expected.map(<[u8]>::to_vec);
        let valid = store
            .transaction([keys[0].as_slice(), keys[1].as_slice()], |entries| {
                let valid = entries
                    .iter()
                    .zip(expected)
                    .all(|(entry, bytes)| entry.as_ref().is_some_and(|e| e.value == bytes));
                ([Change::set(left), Change::set(right)], valid)
            })
            .map_err(err)?;
        if valid {
            Ok(())
        } else {
            Err("transaction read observed missing or wrong full payload".into())
        }
    }
    fn maintain(&self, c: &Config) -> Result<()> {
        match self {
            Self::Nazo(s) => {
                s.sweep_budget(c.shards);
            }
            Self::Durable(s) => {
                s.sweep(c.shards).map_err(err)?;
            }
            Self::Kevy(s) => {
                s.tick();
                s.for_each_shard(|shard| drop(shard.take_expired_keys()));
            }
            Self::Noop => (),
            Self::Resp(_) => {
                return Err("RESP maintenance is server-owned; use --maintenance-ms 0".into());
            }
        }
        Ok(())
    }
}

fn hist() -> Histogram<u64> {
    Histogram::new_with_bounds(1, 3_600_000_000_000, 3).unwrap()
}
struct Latency {
    arrival: Histogram<u64>,
    queue: Histogram<u64>,
    service: Histogram<u64>,
}
impl Latency {
    fn new() -> Self {
        Self {
            arrival: hist(),
            queue: hist(),
            service: hist(),
        }
    }
    fn record(&mut self, a: u64, q: u64, s: u64) {
        self.arrival.record(a).unwrap();
        self.queue.record(q).unwrap();
        self.service.record(s).unwrap();
    }
    fn add(&mut self, v: &Self) {
        self.arrival.add(&v.arrival).unwrap();
        self.queue.add(&v.queue).unwrap();
        self.service.add(&v.service).unwrap();
    }
    fn value(&self) -> Value {
        json!({"arrival_to_finish":quantiles(&self.arrival),"arrival_to_start":quantiles(&self.queue),"start_to_finish":quantiles(&self.service)})
    }
}
struct Measurements {
    read_latency: Latency,
    write_latency: Latency,
    reads: u64,
    writes: u64,
    errors: u64,
    late: u64,
    completed_in_window: u64,
    first_error: Option<String>,
}
impl Measurements {
    fn new() -> Self {
        Self {
            read_latency: Latency::new(),
            write_latency: Latency::new(),
            reads: 0,
            writes: 0,
            errors: 0,
            late: 0,
            completed_in_window: 0,
            first_error: None,
        }
    }
    fn record(
        &mut self,
        times: (u64, u64, u64),
        write: bool,
        error: Option<&str>,
        late: bool,
        in_window: bool,
    ) {
        let (arrival, queue, service) = times;
        if write {
            self.write_latency.record(arrival, queue, service);
        } else {
            self.read_latency.record(arrival, queue, service);
        }
        if write {
            self.writes += 1
        } else {
            self.reads += 1
        }
        self.errors += u64::from(error.is_some());
        self.late += u64::from(late);
        self.completed_in_window += u64::from(in_window);
        if self.first_error.is_none() {
            self.first_error = error.map(str::to_owned);
        }
    }
    fn add(&mut self, other: &Self) {
        self.read_latency.add(&other.read_latency);
        self.write_latency.add(&other.write_latency);
        self.reads += other.reads;
        self.writes += other.writes;
        self.errors += other.errors;
        self.late += other.late;
        self.completed_in_window += other.completed_in_window;
        if self.first_error.is_none() {
            self.first_error = other.first_error.clone();
        }
    }
    fn value(&self) -> Value {
        let mut all = Latency::new();
        all.add(&self.read_latency);
        all.add(&self.write_latency);
        json!({"offered":self.reads+self.writes,"completed":self.reads+self.writes-self.errors,"errors":self.errors,"first_error":self.first_error,
            "reads":self.reads,"writes":self.writes,"late_starts":self.late,"completed_within_measurement_deadline":self.completed_in_window,
            "arrival_to_finish":quantiles(&all.arrival),"arrival_to_start":quantiles(&all.queue),"start_to_finish":quantiles(&all.service),
            "read_latency":self.read_latency.value(),"write_latency":self.write_latency.value()})
    }
}
fn quantiles(h: &Histogram<u64>) -> Value {
    if h.is_empty() {
        return Value::Null;
    }
    json!({"samples":h.len(),"p50_ns":h.value_at_quantile(0.5),"p95_ns":h.value_at_quantile(0.95),
        "p99_ns":h.value_at_quantile(0.99),"p999_ns":(h.len()>=100_000).then(||h.value_at_quantile(0.999)),
        "p999_observed_ns":h.value_at_quantile(0.999),"p999_enough_samples":h.len()>=100_000,
        "recorded_buckets":h.iter_recorded().map(|v| [h.highest_equivalent(v.value_iterated_to()),v.count_at_value()]).collect::<Vec<_>>(),"max_ns":h.max(),"mean_ns":h.mean(),"histogram":"HDR 3 significant digits; all calls incl errors; no timer subtraction"})
}

fn wait_until(target: Instant, spin_ns: u64) {
    loop {
        let Some(left) = target.checked_duration_since(Instant::now()) else {
            return;
        };
        if left.as_nanos() as u64 > spin_ns {
            thread::sleep(left.saturating_sub(Duration::from_nanos(spin_ns)));
        } else {
            std::hint::spin_loop();
        }
    }
}
fn pin(cpu: Option<usize>) -> Result<()> {
    if let Some(cpu) = cpu {
        if cpu >= libc::CPU_SETSIZE as usize {
            return Err("CPU exceeds cpu_set_t".into());
        }
        // cpu_set_t is initialized and CPU_SET checks the range above.
        let mut set = unsafe { std::mem::zeroed::<libc::cpu_set_t>() };
        unsafe {
            libc::CPU_ZERO(&mut set);
            libc::CPU_SET(cpu, &mut set);
        }
        if unsafe { libc::sched_setaffinity(0, std::mem::size_of_val(&set), &set) } != 0 {
            return Err(format!(
                "CPU affinity {cpu}: {}",
                std::io::Error::last_os_error()
            ));
        }
    }
    Ok(())
}
#[derive(Clone, Copy)]
struct Usage {
    cpu_ns: u64,
    voluntary: i64,
    involuntary: i64,
    minor: i64,
    major: i64,
}
fn usage(who: i32) -> Usage {
    let mut u = unsafe { std::mem::zeroed::<libc::rusage>() };
    assert_eq!(unsafe { libc::getrusage(who, &mut u) }, 0);
    let ns = |t: libc::timeval| t.tv_sec as u64 * 1_000_000_000 + t.tv_usec as u64 * 1000;
    Usage {
        cpu_ns: ns(u.ru_utime) + ns(u.ru_stime),
        voluntary: u.ru_nvcsw,
        involuntary: u.ru_nivcsw,
        minor: u.ru_minflt,
        major: u.ru_majflt,
    }
}
fn usage_delta(a: Usage, b: Usage) -> Value {
    json!({"cpu_ns":b.cpu_ns.saturating_sub(a.cpu_ns),"voluntary_context_switches":b.voluntary-a.voluntary,"involuntary_context_switches":b.involuntary-a.involuntary,"minor_faults":b.minor-a.minor,"major_faults":b.major-a.major})
}
fn memory(pid: u32) -> Value {
    let status = std::fs::read_to_string(format!("/proc/{pid}/status")).unwrap_or_default();
    let smaps = std::fs::read_to_string(format!("/proc/{pid}/smaps_rollup")).unwrap_or_default();
    let read = |s: &str, n: &str| {
        s.lines().find_map(|l| {
            l.strip_prefix(n)?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()
        })
    };
    json!({"rss_kib":read(&status,"VmRSS:"),"pss_kib":read(&smaps,"Pss:"),"lifetime_rss_peak_kib":read(&status,"VmHWM:")})
}
fn server_cpu(pid: Option<u32>) -> Option<u64> {
    let s = std::fs::read_to_string(format!("/proc/{}/stat", pid?)).ok()?;
    let fields: Vec<_> = s[s.rfind(')')? + 1..].split_whitespace().collect();
    let ticks = fields.get(11)?.parse::<u64>().ok()? + fields.get(12)?.parse::<u64>().ok()?;
    let hz = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
    (hz > 0).then(|| ticks * 1_000_000_000 / hz as u64)
}

#[derive(Clone, Copy, Default)]
struct CpuStamp {
    wall_before_ns: i64,
    cpu_ns: u64,
    wall_after_ns: i64,
}

#[derive(Clone, Copy, Default)]
struct TraceRecord {
    job: u64,
    key: usize,
    write: bool,
    measured: bool,
    previous_finish_ns: i64,
    before_wait_ns: i64,
    after_wait_ns: i64,
    api_start_ns: i64,
    api_end_ns: i64,
    cpu_before_wait: Option<CpuStamp>,
    cpu_before_api: Option<CpuStamp>,
    cpu_after_api: Option<CpuStamp>,
}

fn relative_ns(t: Instant, origin: Instant) -> i64 {
    if t >= origin {
        t.duration_since(origin).as_nanos() as i64
    } else {
        -(origin.duration_since(t).as_nanos() as i64)
    }
}

fn cpu_stamp(origin: Instant) -> CpuStamp {
    let before = Instant::now();
    let mut t = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // Thread CPU includes user and kernel execution, not time waiting to run.
    assert_eq!(
        unsafe { libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, &mut t) },
        0
    );
    let after = Instant::now();
    CpuStamp {
        wall_before_ns: relative_ns(before, origin),
        cpu_ns: t.tv_sec as u64 * 1_000_000_000 + t.tv_nsec as u64,
        wall_after_ns: relative_ns(after, origin),
    }
}

struct WorkerInput {
    id: usize,
    client: Option<resp::Client>,
    c: Arc<Config>,
    d: Arc<Data>,
    e: Arc<Engine>,
    ready: Arc<Barrier>,
    go: Arc<Barrier>,
    epoch: Arc<OnceLock<Instant>>,
    windows: usize,
    total_jobs: u64,
    total_duration: Duration,
}

struct WorkerOutput {
    bins: Vec<Measurements>,
    checksum: u64,
    warm_errors: u64,
    last_finish: Instant,
    warm_backlog_ns: u64,
    first_measured_start_ns: Option<u64>,
    thread_usage: Value,
    trace: Vec<TraceRecord>,
}

// Const specializations remove all trace probes from the normal worker loop.
fn worker<const TRACE: bool, const CPU: bool, const TX: bool>(
    input: WorkerInput,
) -> Result<WorkerOutput> {
    let WorkerInput {
        id,
        mut client,
        c,
        d,
        e,
        ready,
        go,
        epoch,
        windows,
        total_jobs,
        total_duration,
    } = input;
    // Affinity failure is returned only after the barrier, avoiding a deadlock.
    let pin_result = pin(c.worker_cpus.get(id).copied());
    let mut bins: Vec<_> = (0..windows).map(|_| Measurements::new()).collect();
    // Touch every trace slot before the ready barrier: no trace growth or first
    // page commitment occurs inside measurement. Disabled specialization has no slots.
    let trace_count = if TRACE {
        total_jobs
            .saturating_sub(id as u64)
            .div_ceil(c.workers as u64) as usize
    } else {
        0
    };
    let mut trace = vec![TraceRecord::default(); trace_count];
    for slot in &mut trace {
        black_box(slot).job = u64::MAX;
    }
    let mut trace_index = 0;
    ready.wait();
    go.wait();
    pin_result?;
    let origin = *epoch.get().unwrap();
    let measured_start = origin + Duration::from_millis(c.warmup_ms);
    let measured_end = origin + total_duration;
    let mut measured_thread_before = None;
    let mut checksum = 0u64;
    let mut warm_errors = 0;
    let mut last_finish = origin;
    let mut last_warm_finish = origin;
    let mut first_measured_start = None;
    for j in (id as u64..total_jobs).step_by(c.workers) {
        let scheduled_offset = (u128::from(j) * 1_000_000_000 / u128::from(c.rate)) as u64;
        let arrival = origin + Duration::from_nanos(scheduled_offset);
        let random = mix(j ^ c.seed);
        let k = if random % 100 < c.hot_percent {
            0
        } else {
            (mix(random) as usize) % c.keys
        };
        let write = if c.work == "split" {
            id >= c.readers
        } else {
            c.write(mix(random ^ 0xbb67ae8584caa73b))
        };
        let cpu_before_wait = CPU.then(|| cpu_stamp(origin));
        let before_wait = TRACE.then(Instant::now);
        wait_until(arrival, c.spin_ns);
        let after_wait = TRACE.then(Instant::now);
        let measured = arrival >= measured_start;
        if measured && measured_thread_before.is_none() {
            measured_thread_before = Some(usage(libc::RUSAGE_THREAD));
        }
        let cpu_before_api = CPU.then(|| cpu_stamp(origin));
        let started = Instant::now();
        if measured && first_measured_start.is_none() {
            first_measured_start = Some(started);
        }
        let result = if TX && write {
            let second = (k + 1) % c.keys;
            e.apply_pair(
                [&d.keys[k], &d.keys[second]],
                [&d.values[k], &d.values[second]],
            )
        } else {
            e.apply(&mut client, &d.keys[k], &d.values[k], write)
        };
        let finished = Instant::now();
        let cpu_after_api = CPU.then(|| cpu_stamp(origin));
        if TRACE {
            trace[trace_index] = TraceRecord {
                job: j,
                key: k,
                write,
                measured,
                previous_finish_ns: relative_ns(last_finish, origin),
                before_wait_ns: relative_ns(before_wait.unwrap(), origin),
                after_wait_ns: relative_ns(after_wait.unwrap(), origin),
                api_start_ns: relative_ns(started, origin),
                api_end_ns: relative_ns(finished, origin),
                cpu_before_wait,
                cpu_before_api,
                cpu_after_api,
            };
            trace_index += 1;
        }
        last_finish = finished;
        checksum = checksum.wrapping_add(black_box(k as u64) ^ u64::from(write));
        if measured {
            let q = started.saturating_duration_since(arrival).as_nanos() as u64;
            let a = finished.saturating_duration_since(arrival).as_nanos() as u64;
            let s = finished.duration_since(started).as_nanos() as u64;
            let bin = arrival.duration_since(measured_start).as_secs() as usize;
            bins[bin].record(
                (a, q, s),
                write,
                result.as_ref().err().map(String::as_str),
                q > c.late_ns,
                finished <= measured_end && result.is_ok(),
            );
        } else {
            last_warm_finish = finished;
            warm_errors += u64::from(result.is_err());
        }
    }
    let after = usage(libc::RUSAGE_THREAD);
    Ok(WorkerOutput {
        bins,
        checksum,
        warm_errors,
        last_finish,
        warm_backlog_ns: last_warm_finish
            .saturating_duration_since(measured_start)
            .as_nanos() as u64,
        first_measured_start_ns: first_measured_start
            .map(|t| t.saturating_duration_since(measured_start).as_nanos() as u64),
        thread_usage: usage_delta(measured_thread_before.unwrap_or(after), after),
        trace,
    })
}

fn write_trace(file: std::fs::File, workers: &[Vec<TraceRecord>], c: &Config) -> Result<Value> {
    let mut out = BufWriter::new(file);
    writeln!(out, "worker,configured_cpu,job,key_index,write,measured,arrival_ns,has_previous,previous_finish_ns,before_wait_ns,after_wait_ns,api_start_ns,api_end_ns,cpu_before_wait_wall_start_ns,cpu_before_wait_ns,cpu_before_wait_wall_end_ns,cpu_before_api_wall_start_ns,cpu_before_api_ns,cpu_before_api_wall_end_ns,cpu_after_api_wall_start_ns,cpu_after_api_ns,cpu_after_api_wall_end_ns,second_key_index,logical_keys").map_err(err)?;
    let mut rows = 0u64;
    for (worker, entries) in workers.iter().enumerate() {
        for v in entries {
            let arrival = u128::from(v.job) * 1_000_000_000 / u128::from(c.rate);
            let cpu = c
                .worker_cpus
                .get(worker)
                .map_or_else(String::new, usize::to_string);
            write!(
                out,
                "{worker},{cpu},{},{},{},{},{arrival},{},{},{},{},{},{}",
                v.job,
                v.key,
                u8::from(v.write),
                u8::from(v.measured),
                u8::from(v.job >= c.workers as u64),
                v.previous_finish_ns,
                v.before_wait_ns,
                v.after_wait_ns,
                v.api_start_ns,
                v.api_end_ns
            )
            .map_err(err)?;
            for stamp in [v.cpu_before_wait, v.cpu_before_api, v.cpu_after_api] {
                if let Some(stamp) = stamp {
                    write!(
                        out,
                        ",{},{},{}",
                        stamp.wall_before_ns, stamp.cpu_ns, stamp.wall_after_ns
                    )
                    .map_err(err)?;
                } else {
                    write!(out, ",,,").map_err(err)?;
                }
            }
            if c.work == "tx20" && v.write {
                writeln!(out, ",{},2", (v.key + 1) % c.keys).map_err(err)?;
            } else {
                writeln!(out, ",,1").map_err(err)?;
            }
            rows += 1;
        }
    }
    out.flush().map_err(err)?;
    Ok(json!({
        "schema":"nazo-tail-per-operation-v1", "path":c.trace_file,
        "records":rows, "warmup_included":true, "truncated":false,
        "order":"worker then ascending job; use job for global arrival order",
        "wall_clock_origin":"common start before warmup; signed nanoseconds",
        "cpu_probe_enabled":c.trace_cpu != 0,
        "probe_scope":"CPU stamps bracket clock_gettime(CLOCK_THREAD_CPUTIME_ID); delta includes instrumentation between stamps; resolution and bracket widths must be retained",
        "performance_eligible":false,
        "note":"Traced runs diagnose causes; compare normal trace-off runs for throughput, CPU and tail adoption. CSV is written only after all timed sampling."
    }))
}

fn spawn_worker<const TX: bool>(input: WorkerInput) -> thread::JoinHandle<Result<WorkerOutput>> {
    if input.c.trace_cpu != 0 {
        thread::spawn(move || worker::<true, true, TX>(input))
    } else if input.c.trace_file.is_some() {
        thread::spawn(move || worker::<true, false, TX>(input))
    } else {
        thread::spawn(move || worker::<false, false, TX>(input))
    }
}

fn run(c: Config) -> Result<Value> {
    let data = Arc::new(Data::new(&c));
    let engine = Arc::new(Engine::new(&c, &data)?);
    let mut clients = Vec::new();
    for _ in 0..c.workers {
        clients.push(match engine.as_ref() {
            Engine::Resp(a) => Some(resp::Client::connect(a).map_err(err)?),
            _ => None,
        });
    }
    let windows = c.duration_ms.div_ceil(1000) as usize;
    let backgrounds = usize::from(c.checkpoint_ms > 0) + usize::from(c.maintenance_ms > 0);
    let ready = Arc::new(Barrier::new(c.workers + backgrounds + 1));
    let go = Arc::new(Barrier::new(c.workers + backgrounds + 1));
    let epoch = Arc::new(OnceLock::new());
    let total_ms = c
        .warmup_ms
        .checked_add(c.duration_ms)
        .ok_or("duration overflow")?;
    let total_jobs = u64::try_from((u128::from(total_ms) * u128::from(c.rate)).div_ceil(1000))
        .map_err(|_| "offered count overflow")?;
    let warmup_jobs = u64::try_from((u128::from(c.warmup_ms) * u128::from(c.rate)).div_ceil(1000))
        .map_err(|_| "warmup count overflow")?;
    let expected_measured = total_jobs - warmup_jobs;
    let total_duration = Duration::from_millis(total_ms);
    let trace_sink = if let Some(path) = &c.trace_file {
        if total_jobs > c.trace_max_records || total_ms > i64::MAX as u64 / 1_000_000 {
            return Err(
                "trace exceeds --trace-max-records or signed timestamp range; no samples truncated"
                    .into(),
            );
        }
        usize::try_from(total_jobs)
            .ok()
            .and_then(|n| n.checked_mul(std::mem::size_of::<TraceRecord>()))
            .filter(|n| *n <= isize::MAX as usize)
            .ok_or("trace allocation size overflow")?;
        Some(
            std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(path)
                .map_err(err)?,
        )
    } else {
        None
    };
    let trace_cpu_resolution_ns = if c.trace_cpu != 0 {
        let mut t = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        if unsafe { libc::clock_getres(libc::CLOCK_THREAD_CPUTIME_ID, &mut t) } != 0 {
            return Err(format!(
                "thread CPU clock unavailable: {}",
                std::io::Error::last_os_error()
            ));
        }
        let resolution = t.tv_sec as u64 * 1_000_000_000 + t.tv_nsec as u64;
        let _ = cpu_stamp(Instant::now());
        Some(resolution)
    } else {
        None
    };
    let c = Arc::new(c);
    let mut handles = Vec::new();
    for (id, client) in clients.into_iter().enumerate() {
        let (c, d, e, ready, go, epoch) = (
            c.clone(),
            data.clone(),
            engine.clone(),
            ready.clone(),
            go.clone(),
            epoch.clone(),
        );
        let input = WorkerInput {
            id,
            client,
            c,
            d,
            e,
            ready,
            go,
            epoch,
            windows,
            total_jobs,
            total_duration,
        };
        let handle = if input.c.work == "tx20" {
            spawn_worker::<true>(input)
        } else {
            spawn_worker::<false>(input)
        };
        handles.push(handle);
    }

    let mut bg_handles = Vec::new();
    for (kind, period_ms) in [
        ("checkpoint", c.checkpoint_ms),
        ("maintenance", c.maintenance_ms),
    ] {
        if period_ms == 0 {
            continue;
        }
        let (c, e, ready, go, epoch) = (
            c.clone(),
            engine.clone(),
            ready.clone(),
            go.clone(),
            epoch.clone(),
        );
        bg_handles.push(thread::spawn(move|| {
            let pin_result=pin(c.background_cpu);
            ready.wait(); go.wait();
            pin_result?;
            let origin=*epoch.get().unwrap();
            let measured=origin+Duration::from_millis(c.warmup_ms);
            let mut events=Vec::new();
            let mut cohort_before=None;
            let mut cohort_events=0u64;
            for i in 1..=total_ms.saturating_sub(1)/period_ms {
                let due=origin+Duration::from_millis(i*period_ms);
                wait_until(due,0);
                if due>=measured {
                    if cohort_before.is_none() { cohort_before=Some(usage(libc::RUSAGE_THREAD)); }
                    cohort_events+=1;
                }
                let start=Instant::now();
                let result=if kind=="checkpoint" { e.checkpoint() } else { e.maintain(&c) };
                let end=Instant::now();
                let rel=|t:Instant| if t>=measured { t.duration_since(measured).as_nanos() as i64 } else { -(measured.duration_since(t).as_nanos() as i64) };
                events.push(json!({"kind":kind,"scheduled_ns":rel(due),"start_ns":rel(start),"end_ns":rel(end),"duration_ns":end.duration_since(start).as_nanos() as u64,"error":result.err()}));
            }
            let after=usage(libc::RUSAGE_THREAD);
            let mut cohort_usage=usage_delta(cohort_before.unwrap_or(after),after);
            cohort_usage["kind"]=json!(kind);
            cohort_usage["scheduled_measurement_events"]=json!(cohort_events);
            Ok::<_,String>((events,cohort_usage))
        }));
    }
    ready.wait();
    let origin = Instant::now() + Duration::from_millis(20);
    epoch.set(origin).unwrap();
    go.wait();
    let measured_start = origin + Duration::from_millis(c.warmup_ms);
    let measured_end = origin + total_duration;
    wait_until(measured_start, 0);
    let snapshot_time = Instant::now();
    let before = usage(libc::RUSAGE_SELF);
    let process_before_end = Instant::now();
    let server_before_start = Instant::now();
    let server_before = server_cpu(c.server_pid);
    let server_before_end = Instant::now();
    let memory_before = memory(std::process::id());
    let server_memory_before = c.server_pid.map(memory);
    let mut checksum = 0u64;
    let mut warm_errors = 0u64;
    let mut warmup_backlog_ns = 0u64;
    let mut worker_first_measured_start_ns = Vec::new();
    let mut last_finish = measured_start;
    let mut thread_usage = Vec::new();
    // Join first, then aggregate histograms: aggregation does not run beside workers.
    let mut outputs = Vec::new();
    for h in handles {
        outputs.push(h.join().map_err(|_| "worker panicked")??);
    }
    let mut events = Vec::new();
    let mut bg_usage = Vec::new();
    for h in bg_handles {
        let (thread_events, thread_usage) = h.join().map_err(|_| "background panicked")??;
        events.extend(thread_events);
        bg_usage.push(thread_usage);
    }
    let joined = Instant::now();
    let process_after_start = Instant::now();
    let after = usage(libc::RUSAGE_SELF);
    let process_after_end = Instant::now();
    let server_after_start = Instant::now();
    let server_after = server_cpu(c.server_pid);
    let server_after_end = Instant::now();
    let memory_after = memory(std::process::id());
    let server_memory_after = c.server_pid.map(memory);
    let mut all = Measurements::new();
    let mut per_window: Vec<_> = (0..windows).map(|_| Measurements::new()).collect();
    let mut worker_summaries = Vec::new();
    let mut trace_records = Vec::new();
    for (id, output) in outputs.into_iter().enumerate() {
        let WorkerOutput {
            bins,
            checksum: sum,
            warm_errors: warm,
            last_finish: last,
            warm_backlog_ns: warm_backlog,
            first_measured_start_ns: first_measured,
            thread_usage: thread_u,
            trace,
        } = output;
        checksum = checksum.wrapping_add(sum);
        warm_errors += warm;
        warmup_backlog_ns = warmup_backlog_ns.max(warm_backlog);
        worker_first_measured_start_ns.push(first_measured);
        last_finish = last_finish.max(last);
        thread_usage.push(thread_u.clone());
        let mut worker_all = Measurements::new();
        for (i, bin) in bins.into_iter().enumerate() {
            all.add(&bin);
            per_window[i].add(&bin);
            worker_all.add(&bin);
        }
        worker_summaries.push(json!({"worker":id,"configured_cpu":c.worker_cpus.get(id),
            "metrics":worker_all.value(),"usage":thread_u,"warmup_backlog_ns":warm_backlog,
            "first_measured_start_ns":first_measured}));
        trace_records.push(trace);
    }
    let mut final_client = match engine.as_ref() {
        Engine::Resp(a) => Some(resp::Client::connect(a).map_err(err)?),
        _ => None,
    };
    let mut final_errors = 0u64;
    for (key, value) in data.keys.iter().zip(&data.values) {
        final_errors += u64::from(engine.apply(&mut final_client, key, value, false).is_err());
    }
    let completed = all.reads + all.writes - all.errors;
    let wall_ns = last_finish
        .max(measured_end)
        .duration_since(measured_start)
        .as_nanos() as u64;
    let all_work_ns = joined
        .max(measured_end)
        .duration_since(measured_start)
        .as_nanos() as u64;
    let cpu = after.cpu_ns.saturating_sub(before.cpu_ns);
    let server_cpu_delta = server_before
        .zip(server_after)
        .map(|(a, b)| b.saturating_sub(a));
    let per_window:Vec<_>=per_window.iter().enumerate().map(|(i,m)|json!({"scheduled_window":i,"duration_ms":1000.min(c.duration_ms-i as u64*1000),"metrics":m.value()})).collect();
    let cohort_worker_cpu_ns: u64 = thread_usage
        .iter()
        .map(|u| u["cpu_ns"].as_u64().unwrap())
        .sum();
    let cohort_background_cpu_ns: u64 =
        bg_usage.iter().map(|u| u["cpu_ns"].as_u64().unwrap()).sum();
    let cohort_cpu_ns = cohort_worker_cpu_ns + cohort_background_cpu_ns;
    let is_external = matches!(engine.as_ref(), Engine::Resp(_));
    let cohort_native_cpu_ns = (!is_external).then_some(cohort_cpu_ns);
    let cohort_client_cpu_ns = is_external.then_some(cohort_cpu_ns);
    let rel = |t: Instant| {
        if t >= measured_start {
            t.duration_since(measured_start).as_nanos() as i64
        } else {
            -(measured_start.duration_since(t).as_nanos() as i64)
        }
    };
    let bracket = |start: Instant, end: Instant| json!({"start_ns":rel(start),"end_ns":rel(end),"duration_ns":end.duration_since(start).as_nanos() as u64});
    let cpu_sample_brackets = json!({"relative_to":"measurement_start",
        "process_before":bracket(snapshot_time,process_before_end),"process_after":bracket(process_after_start,process_after_end),
        "server_before":bracket(server_before_start,server_before_end),"server_after":bracket(server_after_start,server_after_end),
        "server_samples_available":server_before.is_some() && server_after.is_some()});
    let total_cpu = if is_external {
        server_cpu_delta.map(|s| cpu + s)
    } else {
        Some(cpu)
    };
    let snapshot_late_ns = snapshot_time
        .saturating_duration_since(measured_start)
        .as_nanos() as u64;
    let cpu_accounting_qualified = warmup_backlog_ns == 0 && snapshot_late_ns <= 1_000_000;
    let semantic_checks_pass = all.reads + all.writes == expected_measured
        && all.errors == 0
        && warm_errors == 0
        && final_errors == 0
        && events.iter().all(|e| e["error"].is_null());
    let trace_metadata = if let Some(file) = trace_sink {
        let mut metadata = write_trace(file, &trace_records, &c)?;
        if metadata["records"].as_u64() != Some(total_jobs) {
            return Err("trace record count disagrees with complete offered schedule".into());
        }
        metadata["cpu_clock_resolution_ns"] = json!(trace_cpu_resolution_ns);
        Some(metadata)
    } else {
        None
    };
    Ok(
        json!({"schema":"acceptance-scheduled-response-v1","config":c.value(),"semantic_checks_pass":semantic_checks_pass,"metrics":all.value(),
        "expected_offered":expected_measured,"expected_warmup_offered":warmup_jobs,
        "api_calls":all.reads+all.writes,"logical_keys_accessed":all.reads+all.writes*if c.work=="tx20" {2} else {1},
        "write_call_contract":if c.work=="tx20" {"one successful atomic two-key transaction; one arrival and one completion"} else {"one single-key replacement"},
        "throughput_unit":"API calls per second; tx20 counts a two-key transaction as one call; do not compare tx20 with competitors' single-key calls as equal semantics",
        "warmup_backlog_ns":warmup_backlog_ns,"worker_first_measured_start_ns":worker_first_measured_start_ns,
        "cpu_accounting_qualified":cpu_accounting_qualified,"cpu_validity_rule":"warmup backlog is zero and process CPU snapshot <= 1ms late; retain all raw observations even when false",
        "warmup_errors":warm_errors,"final_payload_errors":final_errors,"checksum":checksum,
        "completed_ops_per_second_including_drain":completed as f64*1e9/wall_ns as f64,
        "completed_ops_per_second_including_background_drain":completed as f64*1e9/all_work_ns as f64,
        "completed_before_deadline_per_second":all.completed_in_window as f64*1000.0/c.duration_ms as f64,
        "request_drain_ns":last_finish.saturating_duration_since(measured_end).as_nanos() as u64,
        "all_work_drain_ns":joined.saturating_duration_since(measured_end).as_nanos() as u64,
        "cpu_snapshot_late_ns":snapshot_late_ns,
        "process":usage_delta(before,after),"process_cpu_ns_per_completed":(completed>0).then(||cpu as f64/completed as f64),
        "server_cpu_ns":server_cpu_delta,"total_cpu_ns_per_completed":total_cpu.filter(|_|completed>0).map(|s|s as f64/completed as f64),
        "cpu_sample_brackets":cpu_sample_brackets,
        "cohort_worker_cpu_ns":cohort_worker_cpu_ns,"cohort_background_cpu_ns":cohort_background_cpu_ns,
        "cohort_native_cpu_ns":cohort_native_cpu_ns,"cohort_native_cpu_ns_per_completed":cohort_native_cpu_ns.filter(|_|completed>0).map(|s|s as f64/completed as f64),
        "cohort_client_cpu_ns":cohort_client_cpu_ns,"cohort_client_cpu_ns_per_completed":cohort_client_cpu_ns.filter(|_|completed>0).map(|s|s as f64/completed as f64),
        "cohort_cpu_scope":"Sum of calling-thread execution intervals from first measured job/event to thread end; excludes warmup calling intervals, controller setup/aggregation and external server CPU; group-commit boundary attribution is not per-request exact",
        "memory_before":memory_before,"memory_after":memory_after,"server_memory_before":server_memory_before,"server_memory_after":server_memory_after,"worker_usage":thread_usage,
        "windows":per_window,"workers":worker_summaries,"background_events":events,"background_usage":bg_usage,"trace":trace_metadata,
        "limits":["Virtualized shared host unless independently proven otherwise; not a physical-core or PMU proof",
        "Scheduled arrivals are fixed, independent of completion; per-worker FIFO queues are implicit; every scheduled request drains",
        "Sleep pacing and all instrumentation are charged; noop identifies the pacing floor, never subtract it",
        "HDR 3-digit quantiles include errors; only >=100000 observations expose p999_ns; p999_observed_ns is descriptive",
        "Arrival windows group scheduled times; late completions are retained in their original window",
        "Read oracle compares complete key-specific bytes; writes preserve the same payload; this is not a linearizability proof",
        "Memory includes generator data and histograms; external RESP server memory/CPU must also be accounted",
        "RESP includes transport; embedded API does not; report deployment and algorithm conclusions separately",
        "Success after fsync is configured for durable adapters; physical power-loss equivalence requires separate validation",
        "Final full-payload validation and whole-store teardown occur after timing; replacement Drop occurs inside every operation"]}),
    )
}

fn main() {
    match Config::parse().and_then(run) {
        Ok(v) => println!("{}", v),
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn arrivals_cover_all_offered_without_resetting_late_work() {
        let rate = 100_003u64;
        let workers = 4;
        let ms = 1234;
        let count = (ms * rate).div_ceil(1000);
        let mut all: Vec<_> = (0..workers)
            .flat_map(|w| (w..count).step_by(workers as usize))
            .collect();
        all.sort_unstable();
        assert_eq!(all, (0..count).collect::<Vec<_>>());
        assert!(
            (u128::from(count - 1) * 1_000_000_000 / u128::from(rate)) < u128::from(ms) * 1_000_000
        );
    }
    #[test]
    fn stalled_completion_remains_in_arrival_tail_and_error_count() {
        let mut m = Measurements::new();
        m.record(
            (1_000_010, 1_000_000, 10),
            false,
            Some("failed"),
            true,
            false,
        );
        assert_eq!(m.errors, 1);
        assert_eq!(m.late, 1);
        assert_eq!(m.completed_in_window, 0);
        assert!(m.read_latency.arrival.value_at_quantile(0.99) >= 1_000_010);
        assert_eq!(m.read_latency.service.value_at_quantile(0.99), 10);
    }
}
