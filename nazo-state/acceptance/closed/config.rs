use serde::Serialize;
use std::path::PathBuf;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Work {
    Read,
    Miss,
    Write,
    ChangingWrite,
    Mixed20,
    Mixed50,
    TtlRead,
    Churn,
    Tx2,
}
impl Work {
    pub fn ttl(self) -> bool {
        matches!(self, Self::TtlRead | Self::Churn)
    }
}
#[derive(Clone, Debug, Serialize)]
pub struct Config {
    pub engine: String,
    pub workload: Work,
    pub mode: String,
    pub pass: String,
    pub threads: usize,
    pub shards: usize,
    pub keys: usize,
    pub payload: usize,
    pub sample_every: usize,
    pub seconds: f64,
    pub warmup: f64,
    pub seed: u64,
    pub maintenance_ms: u64,
    pub ttl_ms: u64,
    pub pipeline: usize,
    pub io_threads: usize,
    pub server: Option<PathBuf>,
    pub modules: Vec<String>,
    pub directory: PathBuf,
}
impl Config {
    pub fn parse() -> Result<Self, String> {
        let mut c = Self {
            engine: "nazo".into(),
            workload: Work::Read,
            mode: "memory".into(),
            pass: "throughput".into(),
            threads: 1,
            shards: 256,
            keys: 65536,
            payload: 64,
            sample_every: 16,
            seconds: 2.0,
            warmup: 0.25,
            seed: 42,
            maintenance_ms: 100,
            ttl_ms: 3_600_000,
            pipeline: 1,
            io_threads: 1,
            server: None,
            modules: Vec::new(),
            directory: "round8-data".into(),
        };
        let mut args = std::env::args().skip(1);
        while let Some(a) = args.next() {
            if a == "--help" {
                println!(
                    "--engine nazo|kevy|redis|valkey|generator --workload read|miss|write|changing_write|mixed20|mixed50|ttl_read|churn|tx2 --mode memory|durable --pass throughput|sampled|latency|verify --threads N --shards N --keys N --payload N --seconds S --warmup S --seed N --maintenance-ms N --ttl-ms N --pipeline N --io-threads N --server PATH --loadmodule PATH --directory PATH"
                );
                std::process::exit(0);
            }
            let v = args
                .next()
                .ok_or_else(|| format!("missing value for {a}"))?;
            macro_rules! num {
                ($f:ident) => {
                    c.$f = v.parse().map_err(|_| format!("invalid {a}"))?
                };
            }
            match a.as_str() {
                "--engine" => c.engine = v,
                "--mode" => c.mode = v,
                "--pass" => c.pass = v,
                "--workload" => {
                    c.workload = match v.as_str() {
                        "read" => Work::Read,
                        "miss" => Work::Miss,
                        "write" => Work::Write,
                        "changing_write" => Work::ChangingWrite,
                        "mixed20" => Work::Mixed20,
                        "mixed50" => Work::Mixed50,
                        "ttl_read" => Work::TtlRead,
                        "churn" => Work::Churn,
                        "tx2" => Work::Tx2,
                        _ => return Err("unknown workload".into()),
                    }
                }
                "--threads" => num!(threads),
                "--shards" => num!(shards),
                "--keys" => num!(keys),
                "--payload" => num!(payload),
                "--sample-every" => num!(sample_every),
                "--seconds" => num!(seconds),
                "--warmup" => num!(warmup),
                "--seed" => num!(seed),
                "--maintenance-ms" => num!(maintenance_ms),
                "--ttl-ms" => num!(ttl_ms),
                "--pipeline" => num!(pipeline),
                "--io-threads" => num!(io_threads),
                "--loadmodule" => c.modules.push(v),
                "--server" => c.server = Some(v.into()),
                "--directory" => c.directory = v.into(),
                _ => return Err(format!("unknown option {a}")),
            }
        }
        if !["nazo", "kevy", "redis", "valkey", "generator"].contains(&c.engine.as_str())
            || !["memory", "durable"].contains(&c.mode.as_str())
            || !["throughput", "latency", "sampled", "verify"].contains(&c.pass.as_str())
        {
            return Err("unknown engine, mode, or pass".into());
        }
        if !c.sample_every.is_power_of_two()
            || c.threads == 0
            || c.keys < 2
            || c.payload < 16
            || !c.shards.is_power_of_two()
            || c.shards > 65536
            || !c.seconds.is_finite()
            || c.seconds <= 0.0
            || !c.warmup.is_finite()
            || c.warmup < 0.0
            || c.pipeline == 0
            || c.io_threads == 0
        {
            return Err("invalid numeric options".into());
        }
        if c.mode == "durable"
            && (c.engine == "generator" || !matches!(c.workload, Work::Write | Work::ChangingWrite))
        {
            return Err("durable tier supports successful single-key byte writes only".into());
        }
        if c.workload == Work::ChangingWrite && c.threads > c.keys {
            return Err("changing_write requires at least one key per worker".into());
        }
        if c.workload.ttl() && c.maintenance_ms == 0 {
            return Err("shared TTL comparison requires active maintenance on every engine".into());
        }
        if c.workload.ttl() && (c.ttl_ms as f64) < (c.warmup + c.seconds + 30.0) * 1000.0 {
            return Err("this shared TTL tier requires safely-live deadlines; use native exact-expiry tests for boundary/reclamation behavior".into());
        }
        if c.pipeline != 1
            && (!matches!(c.engine.as_str(), "redis" | "valkey")
                || !matches!(c.workload, Work::Read | Work::Write))
        {
            return Err("pipeline is a separately labelled server read/write batch".into());
        }
        if c.engine == "generator"
            && !matches!(
                c.workload,
                Work::Read | Work::Write | Work::ChangingWrite | Work::Mixed20 | Work::Mixed50
            )
        {
            return Err("generator control supports read/write/mixed50".into());
        }
        Ok(c)
    }
}

pub struct Rng(u64);
impl Rng {
    pub fn new(seed: u64) -> Self {
        Self(mix(seed))
    }
    pub fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e3779b97f4a7c15);
        mix(self.0)
    }
}
fn mix(mut x: u64) -> u64 {
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    x ^ (x >> 31)
}
pub type Key = [u8; 16];
pub struct Data {
    pub keys: Vec<Key>,
    pub absent: Vec<Key>,
    values: Vec<u8>,
    pub size: usize,
    pub fingerprints: Vec<[u64; 2]>,
}
impl Data {
    pub fn new(c: &Config) -> Self {
        let key = |n: usize| {
            let mut k = *b"nazo-key00000000";
            k[8..].copy_from_slice(&(n as u64).to_le_bytes());
            k
        };
        let mut d = Self {
            keys: (0..c.keys).map(key).collect(),
            absent: (c.keys..2 * c.keys).map(key).collect(),
            values: vec![0; c.keys * 2 * c.payload],
            size: c.payload,
            fingerprints: Vec::with_capacity(c.keys),
        };
        for i in 0..c.keys {
            for v in 0..2 {
                let start = (i * 2 + v) * c.payload;
                let b = &mut d.values[start..start + c.payload];
                let mut r = Rng::new((i as u64) ^ ((v as u64) << 63) ^ 0x5041594c4f414431);
                for chunk in b.chunks_mut(8) {
                    let n = r.next().to_le_bytes();
                    chunk.copy_from_slice(&n[..chunk.len()]);
                }
                b[..8].copy_from_slice(&(i as u64).to_le_bytes());
                b[c.payload - 8..].copy_from_slice(&(v as u64).to_le_bytes());
            }
            d.fingerprints
                .push([fingerprint(d.value(i, 0)), fingerprint(d.value(i, 1))]);
        }
        d
    }
    pub fn value(&self, i: usize, version: usize) -> &[u8] {
        let start = (i * 2 + version) * self.size;
        &self.values[start..start + self.size]
    }
}
#[inline]
pub fn fingerprint(v: &[u8]) -> u64 {
    if v.len() < 16 {
        return u64::MAX;
    }
    u64::from_le_bytes(v[..8].try_into().unwrap()).rotate_left(17)
        ^ u64::from_le_bytes(v[v.len() - 8..].try_into().unwrap())
        ^ ((v.len() as u64) << 32)
}
pub fn checked_value(
    v: Option<&[u8]>,
    d: &Data,
    i: usize,
    required: bool,
    full: bool,
) -> Result<u64, String> {
    match v {
        Some(v) => {
            let f = fingerprint(v);
            if !d.fingerprints[i].contains(&f) || (full && v != d.value(i, 0) && v != d.value(i, 1))
            {
                return Err(format!("wrong payload for key {i}"));
            }
            Ok(f)
        }
        None if !required => Ok(0),
        None => Err(format!("missing key {i}")),
    }
}
