mod config;
mod engines;
#[allow(dead_code)]
mod kevy_reference;
#[allow(dead_code)]
mod resources;
mod resp;

use config::{Config, Data, Rng, Work};
use engines::{Backend, Worker};
use hdrhistogram::Histogram;
use serde_json::{Value, json};
use std::hint::black_box;
use std::path::Path;
use std::sync::{
    Barrier, OnceLock,
    atomic::{AtomicBool, AtomicU64, Ordering},
    mpsc,
};
use std::time::{Duration, Instant};
type Result<T> = std::result::Result<T, String>;

struct Counts {
    worker_id: usize,
    read_operations: u64,
    write_operations: u64,
    churn_pairs: u64,
    transactions: u64,
    operations: u64,
    checksum: u64,
    elapsed: f64,
    worker_cpu_ns: u64,
    delta: Vec<i64>,
    latency: Histogram<u64>,
    read_latency: Histogram<u64>,
    write_latency: Histogram<u64>,
    error: Option<String>,
}
fn cpu_ns(clock: libc::clockid_t) -> u64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // Linux clocks return a scalar into valid stack memory; this does not touch
    // engine memory. No unsupported PMU event is substituted with a fake count.
    let rc = unsafe { libc::clock_gettime(clock, &mut ts) };
    assert_eq!(rc, 0);
    (ts.tv_sec as u64) * 1_000_000_000 + ts.tv_nsec as u64
}
fn fixed_histogram() -> Histogram<u64> {
    let mut h = Histogram::new_with_bounds(1, 60_000_000_000, 3).unwrap();
    let bins: Vec<_> = h.iter_all().map(|v| v.value_iterated_to()).collect();
    for v in bins {
        h.record(v).unwrap();
    }
    h.reset();
    h
}

fn quantiles(h: &Histogram<u64>) -> Value {
    json!({"samples":h.len(), "p50_ns":(!h.is_empty()).then(|| h.value_at_quantile(0.5)), "p95_ns":(!h.is_empty()).then(|| h.value_at_quantile(0.95)),
        "p99_ns":(!h.is_empty()).then(|| h.value_at_quantile(0.99)), "p999_raw_ns":(!h.is_empty()).then(|| h.value_at_quantile(0.999)),
        "p999_ns":if h.len()>=100_000 {Some(h.value_at_quantile(0.999))}else{None},
        "max_sampled_ns":h.max(), "p999_min_samples":100_000})
}

fn hdr(h: &Histogram<u64>) -> Value {
    let buckets: Vec<[u64; 2]> = h
        .iter_recorded()
        .map(|v| {
            [
                h.highest_equivalent(v.value_iterated_to()),
                v.count_at_value(),
            ]
        })
        .collect();
    json!({"significant_digits":3,"encoding":"[inclusive_bucket_upper_ns,count]","recorded_buckets":buckets})
}

#[allow(clippy::too_many_arguments)]
fn phase<B: Backend>(
    b: &B,
    d: &Data,
    c: &Config,
    seconds: f64,
    timed: bool,
    phase_seed: u64,
    initial_delta: &[i64],
    ticks: f64,
) -> Result<(Value, Vec<i64>)> {
    let mut workers = Vec::new();
    for _ in 0..c.threads {
        workers.push(b.worker(c)?);
    }
    let with_maintenance = c.workload.ttl() && c.maintenance_ms > 0 && b.pid().is_none();
    let ready = Barrier::new(c.threads + 1 + usize::from(with_maintenance));
    let go = Barrier::new(c.threads + 1 + usize::from(with_maintenance));
    let (maintenance_stop, maintenance_rx) = mpsc::channel::<()>();
    let maintenance_count = AtomicU64::new(0);
    let start = OnceLock::new();
    let stop = AtomicBool::new(false);
    let (tx, rx) = mpsc::channel();
    let mut results = Vec::with_capacity(c.threads);
    let mut client_peak = resources::Peaks::default();
    let mut server_peak = resources::Peaks::default();
    let mut total_peak = resources::Peaks::default();
    let (
        cpu_before,
        cpu_after,
        before,
        after,
        server_before,
        server_after,
        maintenance_end_seconds,
        cpu_window_ns,
    ) = std::thread::scope(|scope| -> Result<_> {
        let mut handles = Vec::new();
        for (index, mut w) in workers.into_iter().enumerate() {
            let tx = tx.clone();
            let ready = &ready;
            let go = &go;
            let start = &start;
            let stop = &stop;
            handles.push(scope.spawn(move || {
                let seed = c
                    .seed
                    .wrapping_add((index as u64).wrapping_mul(0x9e3779b97f4a7c15))
                    ^ phase_seed;
                let mut keys = Rng::new(seed);
                let mut choice = Rng::new(seed ^ 0x7265616477726974);
                let mut result = Counts {
                    worker_id: index,
                    read_operations: 0,
                    write_operations: 0,
                    churn_pairs: 0,
                    transactions: 0,
                    operations: 0,
                    checksum: 0,
                    elapsed: 0.0,
                    worker_cpu_ns: 0,
                    delta: vec![0; c.keys],
                    latency: fixed_histogram(),
                    read_latency: fixed_histogram(),
                    write_latency: fixed_histogram(),
                    error: None,
                };
                let mut batch = Vec::with_capacity(c.pipeline);
                ready.wait();
                go.wait();
                let started: Instant = *start.get().unwrap();
                let deadline = started + Duration::from_secs_f64(seconds);
                let cpu_start = cpu_ns(libc::CLOCK_THREAD_CPUTIME_ID);
                let latency = timed && c.pass == "latency";
                let sampled = timed && c.pass == "sampled";
                let mut sampling = Rng::new(seed ^ 0x53414d504c494e47);
                let mut sample_offset = 0usize;
                let full = c.pass == "verify";
                let mut iterations = 0u64;
                loop {
                    // Batch clock checking is charged; generator control reports
                    // the runner's lower bound without subtracting it from engines.
                    if iterations.is_multiple_of(64)
                        && (Instant::now() >= deadline || stop.load(Ordering::Relaxed))
                    {
                        break;
                    }
                    let i = if c.workload == Work::ChangingWrite {
                        let owned = (c.keys + c.threads - 1 - index) / c.threads;
                        index + (keys.next() as usize % owned) * c.threads
                    } else {
                        (keys.next() as usize) % c.keys
                    };
                    let version = if c.workload == Work::ChangingWrite {
                        ((initial_delta[i] + result.delta[i] + 1) & 1) as usize
                    } else {
                        1
                    };
                    let decision = choice.next();
                    let write = if c.workload == Work::Mixed20 {
                        decision.is_multiple_of(5)
                    } else {
                        decision & 1 != 0
                    };
                    if c.pipeline > 1 {
                        batch.clear();
                        batch.push(i);
                        for _ in 1..c.pipeline {
                            batch.push((keys.next() as usize) % c.keys);
                        }
                    }
                    let within_block = iterations as usize & (c.sample_every - 1);
                    if sampled && within_block == 0 {
                        sample_offset = sampling.next() as usize & (c.sample_every - 1);
                    }
                    let entered =
                        (latency || (sampled && within_block == sample_offset)).then(Instant::now);
                    let outcome = if c.pipeline > 1 {
                        w.batch(d, &batch, c.workload == Work::Write, full)
                    } else {
                        w.apply(d, i, write, version, full, c)
                    };
                    if let Some(entered) = entered {
                        let ns = entered.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
                        result.latency.record(ns).unwrap();
                        let is_write = match c.workload {
                            Work::Read | Work::Miss | Work::TtlRead => false,
                            Work::Mixed20 | Work::Mixed50 => write,
                            _ => true,
                        };
                        if is_write {
                            result.write_latency.record(ns).unwrap();
                        } else {
                            result.read_latency.record(ns).unwrap();
                        }
                    }
                    match outcome {
                        Ok(checksum) => {
                            result.checksum = result.checksum.wrapping_add(black_box(checksum))
                        }
                        Err(e) => {
                            result.error = Some(e);
                            stop.store(true, Ordering::Relaxed);
                            break;
                        }
                    }
                    result.operations += c.pipeline as u64;
                    match c.workload {
                        Work::Tx2 => {
                            result.transactions += 1;
                            result.delta[i] += 1;
                            result.delta[(i + 1) % c.keys] -= 1;
                        }
                        Work::Write if c.pipeline > 1 => {
                            result.write_operations += c.pipeline as u64;
                            for i in &batch {
                                result.delta[*i] = 1;
                            }
                        }
                        Work::ChangingWrite => {
                            result.write_operations += 1;
                            result.delta[i] += 1;
                        }
                        Work::Write => {
                            result.write_operations += 1;
                            result.delta[i] = 1;
                        }
                        Work::Churn => {
                            result.churn_pairs += 1;
                            result.delta[i] = 1;
                        }
                        Work::Mixed20 | Work::Mixed50 if write => {
                            result.write_operations += 1;
                            result.delta[i] = 1;
                        }
                        _ => result.read_operations += c.pipeline as u64,
                    }
                    iterations += 1;
                }
                result.worker_cpu_ns = cpu_ns(libc::CLOCK_THREAD_CPUTIME_ID) - cpu_start;
                result.elapsed = started.elapsed().as_secs_f64();
                let _ = tx.send(result);
            }));
        }
        let maintenance_counter = &maintenance_count;
        let ready_ref = &ready;
        let go_ref = &go;
        let maintenance = with_maintenance.then(|| {
            scope.spawn(move || -> Result<()> {
                ready_ref.wait();
                go_ref.wait();
                while let Err(mpsc::RecvTimeoutError::Timeout) =
                    maintenance_rx.recv_timeout(Duration::from_millis(c.maintenance_ms))
                {
                    b.maintain()?;
                    maintenance_counter.fetch_add(1, Ordering::Relaxed);
                }
                Ok(())
            })
        });
        drop(tx);
        ready.wait();
        let before = resources::usage(std::process::id(), ticks);
        let server_before = b.pid().map(|p| resources::usage(p, ticks));
        client_peak.observe(before);
        if let Some(v) = server_before {
            server_peak.observe(v);
        }
        let cpu_window_start = Instant::now();
        let cpu_before = cpu_ns(libc::CLOCK_PROCESS_CPUTIME_ID);
        start.set(Instant::now()).unwrap();
        go.wait();
        while results.len() < c.threads {
            match rx.recv_timeout(Duration::from_millis(100)) {
                Ok(result) => results.push(result),
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    let a = resources::usage(std::process::id(), ticks);
                    let s = b.pid().map(|p| resources::usage(p, ticks));
                    client_peak.observe(a);
                    if let Some(v) = s {
                        server_peak.observe(v);
                    }
                    let mut total = a;
                    if let Some(s) = s {
                        total.rss_kib = a.rss_kib.zip(s.rss_kib).map(|(a, b)| a + b);
                        total.pss_kib = a.pss_kib.zip(s.pss_kib).map(|(a, b)| a + b);
                    }
                    total_peak.observe(total);
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            }
        }
        // In-flight upkeep finishes before CPU/wall accounting stops.
        // The stop/join path is charged, including a sweep delayed by a lock.
        drop(maintenance_stop);
        if let Some(maintenance) = maintenance {
            maintenance.join().map_err(|_| "maintenance panicked")??;
        }
        let maintenance_end_seconds = if with_maintenance {
            start.get().unwrap().elapsed().as_secs_f64()
        } else {
            0.0
        };
        // Capture CPU before histogram merging/final oracle. Thread completion
        // message delivery is inside this interval and is explicitly reported.
        let cpu_after = cpu_ns(libc::CLOCK_PROCESS_CPUTIME_ID);
        let cpu_window_ns = cpu_window_start.elapsed().as_nanos() as u64;
        let after = resources::usage(std::process::id(), ticks);
        let server_after = b.pid().map(|p| resources::usage(p, ticks));
        for h in handles {
            h.join().map_err(|_| "worker panicked")?;
        }
        if results.len() != c.threads {
            return Err("worker exited without result".into());
        }
        Ok((
            cpu_before,
            cpu_after,
            before,
            after,
            server_before,
            server_after,
            maintenance_end_seconds,
            cpu_window_ns,
        ))
    })?;
    let mut operations = 0u64;
    let mut checksum = 0u64;
    let mut wall = seconds.max(maintenance_end_seconds);
    let mut worker_cpu = 0u64;
    let mut actual = [0u64; 4];
    let mut hist = fixed_histogram();
    let mut read_hist = fixed_histogram();
    let mut write_hist = fixed_histogram();
    let mut individual = Vec::new();
    let mut delta = vec![0; c.keys];
    for r in results {
        if let Some(e) = r.error {
            return Err(e);
        }
        operations += r.operations;
        checksum = checksum.wrapping_add(r.checksum);
        wall = wall.max(r.elapsed);
        worker_cpu += r.worker_cpu_ns;
        actual[0] += r.read_operations;
        actual[1] += r.write_operations;
        actual[2] += r.churn_pairs;
        actual[3] += r.transactions;
        individual.push(json!({"worker_id":r.worker_id,"read_operations":r.read_operations,"write_operations":r.write_operations,"churn_pairs":r.churn_pairs,"transactions":r.transactions,"operations":r.operations,"elapsed_seconds":r.elapsed,"worker_cpu_ns":r.worker_cpu_ns,"latency":quantiles(&r.latency)}));
        hist.add(r.latency).map_err(|e| e.to_string())?;
        read_hist.add(r.read_latency).map_err(|e| e.to_string())?;
        write_hist.add(r.write_latency).map_err(|e| e.to_string())?;
        for (a, b) in delta.iter_mut().zip(r.delta) {
            if matches!(c.workload, Work::Tx2 | Work::ChangingWrite) {
                *a += b;
            } else {
                *a |= b;
            }
        }
    }
    client_peak.observe(after);
    if let Some(v) = server_after {
        server_peak.observe(v);
    }
    for (a, b) in [(before, server_before), (after, server_after)] {
        let mut total = a;
        if let Some(b) = b {
            total.rss_kib = a.rss_kib.zip(b.rss_kib).map(|(x, y)| x + y);
            total.pss_kib = a.pss_kib.zip(b.pss_kib).map(|(x, y)| x + y);
        }
        total_peak.observe(total);
    }
    let client_cpu = cpu_after - cpu_before;
    let server_cpu = server_before
        .zip(server_after)
        .and_then(|(a, b)| a.cpu_seconds.zip(b.cpu_seconds).map(|(a, b)| (b - a) * 1e9));
    if operations == 0 {
        return Err("no completed operations".into());
    }
    if b.pid().is_some() && server_cpu.is_none() {
        return Err("server CPU accounting unavailable".into());
    }
    for usage in [Some(before), Some(after), server_before, server_after]
        .into_iter()
        .flatten()
    {
        if usage.rss_kib.is_none() || usage.pss_kib.is_none() {
            return Err("required RSS/PSS accounting unavailable".into());
        }
    }
    let total_cpu = client_cpu as f64 + server_cpu.unwrap_or(0.0);
    let recorded_buckets: Vec<[u64; 2]> = hist
        .iter_recorded()
        .map(|v| {
            [
                hist.highest_equivalent(v.value_iterated_to()),
                v.count_at_value(),
            ]
        })
        .collect();
    Ok((
        json!({"operations":operations,"read_operations":actual[0],"write_operations":actual[1],"churn_pairs":actual[2],"transactions":actual[3],"elapsed_seconds":wall,"operations_per_second":operations as f64/wall,"checksum":checksum,
        "latency_kind":if c.pipeline>1{"closed_loop_batch_completion"}else{"closed_loop_adapter_api_wall"},"latency":quantiles(&hist),"read_latency":quantiles(&read_hist),"write_latency":quantiles(&write_hist),"sampling": {"kind":if c.pass=="sampled"{"one independently random operation per block"}else{c.pass.as_str()},"block_operations":c.sample_every,"schedule_independent_of_key_and_role":true},"latency_hdr":{"significant_digits":3,"encoding":"[inclusive_bucket_upper_ns,count]","recorded_buckets":recorded_buckets},"workers":individual,
        "process_cpu_before_ns":cpu_before,"process_cpu_after_ns":cpu_after,"client_cpu_ns":client_cpu,"process_cpu_wall_window_ns":cpu_window_ns,"worker_cpu_ns":worker_cpu,"server_cpu_ns":server_cpu,"total_cpu_ns_per_operation":total_cpu/operations as f64,"total_mean_cpu_cores":total_cpu/1e9/wall,
        "read_latency_hdr":hdr(&read_hist),"write_latency_hdr":hdr(&write_hist),
        "client_before":before,"client_after":after,"server_before":server_before,"server_after":server_after,
        "client_sampled_peak":client_peak,"server_sampled_peak":server_peak,"total_sampled_peak":total_peak,
        "clock_check_interval_operations_per_worker":64*c.pipeline,"instrumented":matches!(c.pass.as_str(),"latency"|"sampled"),"maintenance_calls":maintenance_count.load(Ordering::Relaxed),"maintenance_completion_seconds":maintenance_end_seconds,"errors":0}),
        delta,
    ))
}

fn verify<B: Backend>(b: &B, d: &Data, c: &Config, delta: &[i64]) -> Result<Value> {
    if c.engine == "generator" {
        return Ok(json!({"kind":"generator_no_engine","verified_keys":0}));
    }
    let actual = b.snapshot(d, c)?;
    if actual.len() != d.keys.len() {
        return Err("snapshot size mismatch".into());
    }
    for (i, v) in actual.iter().enumerate() {
        if c.workload == Work::Tx2 {
            if v.as_slice() != delta[i].to_le_bytes() {
                return Err(format!("counter oracle mismatch at {i}"));
            }
        } else if v.as_slice()
            != d.value(
                i,
                if c.workload == Work::ChangingWrite {
                    (delta[i] & 1) as usize
                } else {
                    usize::from(delta[i] != 0)
                },
            )
        {
            return Err(format!("exact final payload mismatch at {i}"));
        }
    }
    Ok(
        json!({"kind":if c.workload==Work::Tx2{"exact_per_key_net_delta"}else{"exact_key_and_version_full_payload"},"verified_keys":d.keys.len(),"changed_keys":delta.iter().filter(|v|if c.workload==Work::ChangingWrite{**v&1!=0}else{**v!=0}).count(),"passed":true}),
    )
}

fn execute<B: Backend>(b: &B, d: &Data, c: &Config, ticks: f64) -> Result<(Value, Vec<i64>)> {
    let populated = resources::usage(std::process::id(), ticks);
    let server_populated = b.pid().map(|p| resources::usage(p, ticks));
    let mut total_delta = vec![0; c.keys];
    let mut warmup = Value::Null;
    if c.warmup > 0.0 {
        let (warm_metrics, warm) =
            phase(b, d, c, c.warmup, false, 0x5741524d, &total_delta, ticks)?;
        total_delta = warm;
        warmup = warm_metrics;
    }
    let (measurement, delta) = phase(
        b,
        d,
        c,
        c.seconds,
        true,
        0x4d454153555245,
        &total_delta,
        ticks,
    )?;
    for (a, b) in total_delta.iter_mut().zip(delta) {
        if matches!(c.workload, Work::Tx2 | Work::ChangingWrite) {
            *a += b;
        } else {
            *a |= b;
        }
    }
    let oracle = verify(b, d, c, &total_delta)?;
    Ok((
        json!({"warmup":warmup,"measurement":measurement,"oracle":oracle,"populated_client":populated,"populated_server":server_populated,"effective_configuration":b.configuration()}),
        total_delta,
    ))
}

fn run(c: &Config, d: &Data, path: &Path, ticks: f64) -> Result<Value> {
    match c.engine.as_str() {
        "nazo" if c.mode == "memory" => {
            let b = engines::Nazo::new(c, d);
            Ok(execute(&b, d, c, ticks)?.0)
        }
        "nazo" => {
            let b = engines::Durable::open(c, d, path, true)?;
            let (mut result, delta) = execute(&b, d, c, ticks)?;
            drop(b);
            let b = engines::Durable::open(c, d, path, false)?;
            result["clean_reopen_oracle"] = verify(&b, d, c, &delta)?;
            Ok(result)
        }
        "kevy" => {
            let b = engines::Kevy::open(c, d, path, true)?;
            let (mut result, delta) = execute(&b, d, c, ticks)?;
            if c.mode == "durable" {
                b.sync()?;
                drop(b);
                let b = engines::Kevy::open(c, d, path, false)?;
                result["clean_reopen_oracle"] = verify(&b, d, c, &delta)?;
            }
            Ok(result)
        }
        "redis" | "valkey" => {
            let mut b = engines::Server::open(c, d, path, true)?;
            let (mut result, delta) = execute(&b, d, c, ticks)?;
            if c.mode == "durable" {
                b.clean_stop()?;
                drop(b);
                let mut b = engines::Server::open(c, d, path, false)?;
                result["clean_reopen_oracle"] = verify(&b, d, c, &delta)?;
                b.clean_stop()?;
            }
            Ok(result)
        }
        "generator" => Ok(execute(&engines::Generator, d, c, ticks)?.0),
        _ => Err("unknown engine".into()),
    }
}
fn main() -> Result<()> {
    let c = Config::parse()?;
    let ticks = resources::ticks_per_second()?;
    let process_start = resources::usage(std::process::id(), ticks);
    let data = Data::new(&c);
    let data_only = resources::usage(std::process::id(), ticks);
    std::fs::create_dir_all(&c.directory).map_err(|e| e.to_string())?;
    let directory = c.directory.join(format!(
        "{}-{}-{}",
        c.engine,
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    std::fs::create_dir(&directory).map_err(|e| e.to_string())?;
    let result = run(&c, &data, &directory, ticks);
    match result {
        Ok(result) => {
            println!(
                "{}",
                json!({"harness":"acceptance-closed-v1","config":c,"process_start":process_start,"data_only":data_only,"result":result,
            "contract":{"byte_read":"borrowed length/key/version fingerprint; verify pass checks all bytes; exact final oracle in every run","byte_write":"ordinary write repeats version one; changing_write alternates version zero/one on worker-owned keys, preserving warmup counts","churn":"GETDEL + TTL SET pair, not transaction; safely-live TTL; embedded in-flight upkeep tail charged; server CPU charged during measured interval","transaction":"successful prevalidated two-key +1/-1; exact per-key oracle, no arbitrary failure equivalence","durability":"configured sync-success write; effective server settings and clean reopen, not crash or power-loss proof","resources":"client process plus managed server; sampled RSS/PSS including dataset, workers, runtime; client CPU high-resolution process clock; server CPU proc ticks","latency":"closed-loop; pipeline samples whole batch; never divided by depth","generator":"runner lower-bound control, never subtracted"}})
            );
            std::fs::remove_dir_all(&directory).map_err(|e| e.to_string())?;
            Ok(())
        }
        Err(e) => {
            eprintln!("run failed; retained {}: {e}", directory.display());
            Err(e)
        }
    }
}

#[cfg(test)]
mod oracle_tests {
    use super::*;
    struct Snapshot(Vec<Vec<u8>>);
    impl Backend for Snapshot {
        type Worker<'a> = engines::GeneratorWorker;
        fn worker(&self, _: &Config) -> Result<Self::Worker<'_>> {
            Ok(engines::GeneratorWorker)
        }
        fn maintain(&self) -> Result<()> {
            Ok(())
        }
        fn snapshot(&self, _: &Data, _: &Config) -> Result<Vec<Vec<u8>>> {
            Ok(self.0.clone())
        }
    }
    fn config(workload: Work) -> Config {
        Config {
            engine: "nazo".into(),
            workload,
            mode: "memory".into(),
            pass: "verify".into(),
            threads: 1,
            shards: 1,
            keys: 2,
            payload: 64,
            sample_every: 16,
            seconds: 0.01,
            warmup: 0.0,
            seed: 42,
            maintenance_ms: 100,
            ttl_ms: 3_600_000,
            pipeline: 1,
            io_threads: 1,
            server: None,
            modules: Vec::new(),
            directory: "unused".into(),
        }
    }
    #[test]
    fn acknowledged_noop_write_fails_terminal_oracle() {
        let c = config(Work::Write);
        let d = Data::new(&c);
        let stale = Snapshot(vec![d.value(0, 0).to_vec(), d.value(1, 0).to_vec()]);
        assert!(verify(&stale, &d, &c, &[1, 0]).is_err());
        let correct = Snapshot(vec![d.value(0, 1).to_vec(), d.value(1, 0).to_vec()]);
        assert!(verify(&correct, &d, &c, &[1, 0]).is_ok());
    }
    #[test]
    fn changing_write_uses_cumulative_warmup_and_measurement_parity() {
        let c = config(Work::ChangingWrite);
        let d = Data::new(&c);
        let final_values = Snapshot(vec![d.value(0, 0).to_vec(), d.value(1, 1).to_vec()]);
        // Two successful replacements return key zero to v0; three leave key one at v1.
        assert!(verify(&final_values, &d, &c, &[2, 3]).is_ok());
        assert!(verify(&final_values, &d, &c, &[1, 3]).is_err());
    }
    #[test]
    fn conservation_alone_does_not_satisfy_transaction_oracle() {
        let c = config(Work::Tx2);
        let d = Data::new(&c);
        let wrong = Snapshot(vec![
            1i64.to_le_bytes().to_vec(),
            (-1i64).to_le_bytes().to_vec(),
        ]);
        assert!(verify(&wrong, &d, &c, &[-1, 1]).is_err());
    }
    #[test]
    fn full_oracle_catches_corruption_outside_consumed_endpoints() {
        let c = config(Work::Read);
        let d = Data::new(&c);
        let mut corrupted = d.value(0, 0).to_vec();
        corrupted[12] ^= 1;
        assert!(config::checked_value(Some(&corrupted), &d, 0, true, false).is_ok());
        assert!(config::checked_value(Some(&corrupted), &d, 0, true, true).is_err());
        assert!(
            verify(
                &Snapshot(vec![corrupted, d.value(1, 0).to_vec()]),
                &d,
                &c,
                &[0, 0]
            )
            .is_err()
        );
    }
}
