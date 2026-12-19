#[allow(dead_code)]
#[path = "../closed/config.rs"]
mod config;
use config::{Config, Data, Rng, checked_value};
use hdrhistogram::Histogram;
use kevy_embedded::{Config as KevyConfig, Store as Kevy};
use nazo_state::ByteStore;
use std::hint::black_box;
use std::sync::{Barrier, mpsc};
use std::time::Instant;

const OPS: usize = 4_194_304;
fn cpu(id: libc::clockid_t) -> u64 {
    let mut t = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    assert_eq!(unsafe { libc::clock_gettime(id, &mut t) }, 0);
    t.tv_sec as u64 * 1_000_000_000 + t.tv_nsec as u64
}
fn pin(c: usize) {
    unsafe {
        let mut set: libc::cpu_set_t = std::mem::zeroed();
        libc::CPU_SET(c, &mut set);
        assert_eq!(
            libc::sched_setaffinity(0, std::mem::size_of_val(&set), &set),
            0
        );
        assert_eq!(libc::sched_getcpu(), c as i32);
    }
}
fn hist() -> Histogram<u64> {
    let mut h = Histogram::new_with_bounds(1, 60_000_000_000, 3).unwrap();
    let bins: Vec<_> = h.iter_all().map(|v| v.value_iterated_to()).collect();
    for v in bins {
        h.record(v).unwrap();
    }
    h.reset();
    h
}
fn run<const MODE: u8>(
    seed: u64,
    keys: usize,
    h: &mut Histogram<u64>,
    role: &mut Histogram<u64>,
    mut read: impl FnMut(usize) -> u64,
) -> u64 {
    let mut r = Rng::new(seed);
    let mut selector = Rng::new(seed ^ 0x53414d504c455231);
    let mut at = 0;
    let mut sum = 0u64;
    for n in 0..OPS {
        let idx = r.next() as usize % keys;
        if MODE == 2 && n % 16 == 0 {
            at = selector.next() as usize & 15;
        }
        let timed = MODE == 1 || MODE == 3 || (MODE == 2 && n % 16 == at);
        let start = timed.then(Instant::now);
        let result = read(idx);
        if let Some(t) = start {
            let ns = t.elapsed().as_nanos() as u64;
            if MODE == 1 {
                black_box(ns);
            } else {
                h.record(ns).unwrap();
                role.record(ns).unwrap();
            }
        }
        sum = sum.wrapping_add(black_box(result));
    }
    sum
}
fn phase(
    mode: usize,
    seed: u64,
    keys: usize,
    h: &mut Histogram<u64>,
    role: &mut Histogram<u64>,
    read: impl FnMut(usize) -> u64,
) -> u64 {
    match mode {
        0 => run::<0>(seed, keys, h, role, read),
        1 => run::<1>(seed, keys, h, role, read),
        2 => run::<2>(seed, keys, h, role, read),
        3 => run::<3>(seed, keys, h, role, read),
        _ => unreachable!(),
    }
}

fn main() {
    let rep: usize = std::env::var("ACCEPTANCE_BLOCK").unwrap().parse().unwrap();
    let cpus: Vec<usize> = std::env::var("ACCEPTANCE_CPUS")
        .unwrap()
        .split(',')
        .map(|n| n.parse().unwrap())
        .collect();
    assert!(rep < 4 && cpus.len() == 4);
    let c = Config::parse().unwrap();
    let d = Data::new(&c);
    let nazo = ByteStore::new(c.shards);
    let kevy = Kevy::open(
        KevyConfig::default()
            .with_shards(c.shards)
            .with_ttl_reaper_manual(),
    )
    .unwrap();
    for (i, k) in d.keys.iter().enumerate() {
        nazo.set(k, d.value(i, 0));
        kevy.set(k, d.value(i, 0)).unwrap();
    }
    for (i, k) in d.keys.iter().enumerate() {
        nazo.read(k, |v| assert_eq!(v.unwrap(), d.value(i, 0)));
        kevy.get_with(k, |v| assert_eq!(v.unwrap(), d.value(i, 0)))
            .unwrap();
    }
    let mut phases = Vec::new();
    for &mode in &[[0, 1, 3, 2], [1, 2, 0, 3], [2, 3, 1, 0], [3, 0, 2, 1]][rep] {
        for engine in [rep % 2, (rep + 1) % 2] {
            phases.push((engine, mode));
        }
    }
    let barrier = Barrier::new(cpus.len() + 1);
    let (tx, rx) = mpsc::channel();
    std::thread::scope(|scope| {
        for (id, &core) in cpus.iter().enumerate() {
            let tx = tx.clone();
            let b = &barrier;
            let phases = &phases;
            let d = &d;
            let nazo = &nazo;
            let kevy = &kevy;
            scope.spawn(move || {
                pin(core);
                let seed =
                    (0x42080000u64 + rep as u64) ^ (id as u64).wrapping_mul(0x9e3779b97f4a7c15);
                let mut rng = Rng::new(seed);
                let expected = (0..OPS).fold(0u64, |a, _| {
                    a.wrapping_add(d.fingerprints[rng.next() as usize % d.keys.len()][0])
                });
                let mut h = hist();
                let mut role = hist();
                for &(engine, mode) in phases {
                    h.reset();
                    role.reset();
                    b.wait();
                    b.wait();
                    let start = cpu(libc::CLOCK_THREAD_CPUTIME_ID);
                    let sum = if engine == 0 {
                        phase(mode, seed, d.keys.len(), &mut h, &mut role, |i| {
                            nazo.read(&d.keys[i], |v| checked_value(v, d, i, true, false).unwrap())
                        })
                    } else {
                        phase(mode, seed, d.keys.len(), &mut h, &mut role, |i| {
                            kevy.get_with(&d.keys[i], |v| {
                                checked_value(v, d, i, true, false).unwrap()
                            })
                            .unwrap()
                        })
                    };
                    let worker_ns = cpu(libc::CLOCK_THREAD_CPUTIME_ID) - start;
                    b.wait();
                    b.wait();
                    assert_eq!(sum, expected);
                    assert_eq!(h.len(), role.len());
                    assert_eq!(
                        h.len(),
                        match mode {
                            2 => OPS as u64 / 16,
                            3 => OPS as u64,
                            _ => 0,
                        }
                    );
                    tx.send((h.clone(), worker_ns)).unwrap();
                }
            });
        }
        for &(engine, mode) in &phases {
            barrier.wait();
            let before = cpu(libc::CLOCK_PROCESS_CPUTIME_ID);
            let start = Instant::now();
            barrier.wait();
            barrier.wait();
            let wall = start.elapsed().as_nanos() as u64;
            let used = cpu(libc::CLOCK_PROCESS_CPUTIME_ID) - before;
            barrier.wait();
            let mut merged = Histogram::new(3).unwrap();
            let mut workers_ns = 0;
            for _ in &cpus {
                let (h, n) = rx.recv().unwrap();
                merged.add(h).unwrap();
                workers_ns += n;
            }
            println!(
                "{}",
                serde_json::json!({"block":rep,"engine":(["nazo","kevy"][engine]),"mode":(["none","clock","sampled","full"][mode]),
                "ops":OPS*cpus.len(),"samples":merged.len(),"wall_ns":wall,"process_ns":used,"worker_ns":workers_ns,
                "recorded_buckets":merged.iter_recorded().map(|v| [merged.highest_equivalent(v.value_iterated_to()),v.count_at_value()]).collect::<Vec<_>>(),
                "p50_ns":(!merged.is_empty()).then(||merged.value_at_quantile(0.5)),"p95_ns":(!merged.is_empty()).then(||merged.value_at_quantile(0.95)),"p99_ns":(!merged.is_empty()).then(||merged.value_at_quantile(0.99)),
                "p999_ns":(merged.len()>=100000).then(||merged.value_at_quantile(0.999))})
            );
        }
    });
}
