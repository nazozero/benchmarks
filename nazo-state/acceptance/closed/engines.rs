use crate::config::{Config, Data, Work, checked_value};
use crate::{kevy_reference, resp};
use nazo_state::DurableStore;
use serde_json::{Value, json};
use std::fs::File;
use std::net::TcpListener;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};
type Result<T> = std::result::Result<T, String>;
fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

pub trait Worker: Send {
    fn apply(
        &mut self,
        d: &Data,
        i: usize,
        write: bool,
        version: usize,
        full: bool,
        c: &Config,
    ) -> Result<u64>;
    fn batch(&mut self, _d: &Data, _indices: &[usize], _write: bool, _full: bool) -> Result<u64> {
        Err("batch unsupported".into())
    }
}
pub trait Backend: Sync {
    type Worker<'a>: Worker
    where
        Self: 'a;
    fn worker(&self, c: &Config) -> Result<Self::Worker<'_>>;
    fn maintain(&self) -> Result<()>;
    fn snapshot(&self, d: &Data, c: &Config) -> Result<Vec<Vec<u8>>>;
    fn pid(&self) -> Option<u32> {
        None
    }
    fn configuration(&self) -> Value {
        Value::Null
    }
}

pub struct Nazo {
    bytes: nazo_state::ByteStore,
    shards: usize,
}
pub struct NazoWorker<'a>(&'a Nazo);
impl Nazo {
    pub fn new(c: &Config, d: &Data) -> Self {
        let bytes = nazo_state::ByteStore::new(c.shards);
        let deadline = Instant::now() + Duration::from_millis(c.ttl_ms);
        for (i, k) in d.keys.iter().enumerate() {
            if c.workload == Work::Tx2 {
                bytes.set(k, &0i64.to_le_bytes());
            } else {
                bytes
                    .put(k, d.value(i, 0), c.workload.ttl().then_some(deadline))
                    .unwrap();
            }
        }
        Self {
            bytes,
            shards: c.shards,
        }
    }
}
impl Worker for NazoWorker<'_> {
    #[inline]
    fn apply(
        &mut self,
        d: &Data,
        i: usize,
        write: bool,
        version: usize,
        full: bool,
        c: &Config,
    ) -> Result<u64> {
        if c.workload == Work::Tx2 {
            return self
                .0
                .bytes
                .transaction([&d.keys[i], &d.keys[(i + 1) % d.keys.len()]], |v| {
                    let a = i64::from_le_bytes(v[0].unwrap().value.try_into().unwrap()) + 1;
                    let b = i64::from_le_bytes(v[1].unwrap().value.try_into().unwrap()) - 1;
                    (
                        [
                            nazo_state::Change::set(a.to_le_bytes().to_vec()),
                            nazo_state::Change::set(b.to_le_bytes().to_vec()),
                        ],
                        a as u64,
                    )
                })
                .map_err(err);
        }
        let s = &self.0.bytes;
        match c.workload {
            Work::Read | Work::TtlRead => {
                s.read(&d.keys[i], |v| checked_value(v, d, i, true, full))
            }
            Work::Miss => s.read(&d.absent[i], |v| {
                if v.is_none() {
                    Ok(0)
                } else {
                    Err("false hit".into())
                }
            }),
            Work::Mixed20 | Work::Mixed50 if !write => {
                s.read(&d.keys[i], |v| checked_value(v, d, i, true, full))
            }
            Work::Write | Work::ChangingWrite | Work::Mixed20 | Work::Mixed50 => {
                s.set(&d.keys[i], d.value(i, version));
                Ok(0)
            }
            Work::Churn => {
                let old = s.remove(&d.keys[i]);
                let sum = checked_value(old.as_deref(), d, i, false, full)?;
                s.put(
                    &d.keys[i],
                    d.value(i, version),
                    Some(Instant::now() + Duration::from_millis(c.ttl_ms)),
                )
                .map_err(err)?;
                Ok(sum)
            }
            Work::Tx2 => unreachable!(),
        }
    }
}
impl Backend for Nazo {
    type Worker<'a> = NazoWorker<'a>;
    fn worker(&self, _: &Config) -> Result<Self::Worker<'_>> {
        Ok(NazoWorker(self))
    }
    fn maintain(&self) -> Result<()> {
        self.bytes.sweep_budget(self.shards);
        Ok(())
    }
    fn snapshot(&self, d: &Data, _: &Config) -> Result<Vec<Vec<u8>>> {
        d.keys
            .iter()
            .map(|k| {
                self.bytes
                    .get_owned(k)
                    .ok_or_else(|| "missing final value".into())
            })
            .collect()
    }
}
pub struct Durable {
    store: DurableStore,
    shards: usize,
}
pub struct DurableWorker<'a>(&'a Durable);
impl Durable {
    pub fn open(c: &Config, d: &Data, path: &Path, initialize: bool) -> Result<Self> {
        let store = DurableStore::open_with_shards(path, c.shards).map_err(err)?;
        if initialize {
            for (i, k) in d.keys.iter().enumerate() {
                store
                    .insert(k.to_vec(), d.value(i, 0).to_vec())
                    .map_err(err)?;
            }
        }
        Ok(Self {
            store,
            shards: c.shards,
        })
    }
}
impl Worker for DurableWorker<'_> {
    fn apply(
        &mut self,
        d: &Data,
        i: usize,
        _: bool,
        version: usize,
        _: bool,
        _: &Config,
    ) -> Result<u64> {
        self.0
            .store
            .insert(d.keys[i].to_vec(), d.value(i, version).to_vec())
            .map_err(err)?;
        Ok(0)
    }
}
impl Backend for Durable {
    type Worker<'a> = DurableWorker<'a>;
    fn worker(&self, _: &Config) -> Result<Self::Worker<'_>> {
        Ok(DurableWorker(self))
    }
    fn maintain(&self) -> Result<()> {
        self.store.sweep(self.shards).map_err(err)?;
        Ok(())
    }
    fn snapshot(&self, d: &Data, _: &Config) -> Result<Vec<Vec<u8>>> {
        d.keys
            .iter()
            .map(|k| {
                self.store
                    .read(k, |v| v.map(<[u8]>::to_vec))
                    .map_err(err)?
                    .ok_or_else(|| "missing recovered value".into())
            })
            .collect()
    }
    fn configuration(&self) -> Value {
        json!({"sync_policy":"append + sync_data before publication/success", "failure_contract":"Nazo native contract"})
    }
}

pub struct Kevy {
    store: kevy_reference::Kevy,
}
pub struct KevyWorker<'a>(&'a Kevy);
impl Kevy {
    pub fn open(c: &Config, d: &Data, path: &Path, initialize: bool) -> Result<Self> {
        let store = if c.mode == "durable" {
            kevy_reference::Kevy::durable(path, c.shards)
        } else {
            kevy_reference::Kevy::memory(c.shards)
        }
        .map_err(err)?;
        if initialize {
            for (i, k) in d.keys.iter().enumerate() {
                if c.workload == Work::Tx2 {
                    store.set(k, b"0").map_err(err)?;
                } else if c.workload.ttl() {
                    store
                        .set_ttl(k, d.value(i, 0), Duration::from_millis(c.ttl_ms))
                        .map_err(err)?;
                } else {
                    store.set(k, d.value(i, 0)).map_err(err)?;
                }
            }
        }
        Ok(Self { store })
    }
    pub fn sync(&self) -> Result<()> {
        self.store.sync().map_err(err)
    }
}
impl Worker for KevyWorker<'_> {
    #[inline]
    fn apply(
        &mut self,
        d: &Data,
        i: usize,
        write: bool,
        version: usize,
        full: bool,
        c: &Config,
    ) -> Result<u64> {
        let s = &self.0.store;
        match c.workload {
            Work::Read | Work::TtlRead => s
                .with_value(&d.keys[i], |v| checked_value(v, d, i, true, full))
                .map_err(err)?,
            Work::Miss => s
                .with_value(&d.absent[i], |v| {
                    if v.is_none() {
                        Ok(0)
                    } else {
                        Err("false hit".into())
                    }
                })
                .map_err(err)?,
            Work::Mixed20 | Work::Mixed50 if !write => s
                .with_value(&d.keys[i], |v| checked_value(v, d, i, true, full))
                .map_err(err)?,
            Work::Write | Work::ChangingWrite | Work::Mixed20 | Work::Mixed50 => {
                s.set(&d.keys[i], d.value(i, version)).map_err(err)?;
                Ok(0)
            }
            Work::Churn => {
                let old = s.take(&d.keys[i]).map_err(err)?;
                let sum = checked_value(old.as_deref(), d, i, false, full)?;
                s.set_ttl(
                    &d.keys[i],
                    d.value(i, version),
                    Duration::from_millis(c.ttl_ms),
                )
                .map_err(err)?;
                Ok(sum)
            }
            Work::Tx2 => s
                .increment_pair(&d.keys[i], &d.keys[(i + 1) % d.keys.len()])
                .map(|v| v as u64)
                .map_err(err),
        }
    }
}
impl Backend for Kevy {
    type Worker<'a> = KevyWorker<'a>;
    fn worker(&self, _: &Config) -> Result<Self::Worker<'_>> {
        Ok(KevyWorker(self))
    }
    fn maintain(&self) -> Result<()> {
        self.store.maintain();
        Ok(())
    }
    fn snapshot(&self, d: &Data, c: &Config) -> Result<Vec<Vec<u8>>> {
        d.keys
            .iter()
            .map(|k| {
                let bytes = self.store.get(k).map_err(err)?.ok_or("missing final key")?;
                if c.workload == Work::Tx2 {
                    let n = std::str::from_utf8(&bytes)
                        .map_err(err)?
                        .parse::<i64>()
                        .map_err(err)?;
                    Ok(n.to_le_bytes().to_vec())
                } else {
                    Ok(bytes)
                }
            })
            .collect()
    }
    fn configuration(&self) -> Value {
        json!({"api":"get_with / set (copies input to Vec)","durability":"AppendFsync::Always when durable","transaction":"successful prevalidated atomic_all_shards; no generic panic/crash equivalence"})
    }
}

const PAIR: &[u8] =
    b"local a=redis.call('INCRBY',KEYS[1],1);redis.call('INCRBY',KEYS[2],-1);return a";
pub struct Server {
    child: Child,
    address: String,
    script: Vec<u8>,
    configuration: Value,
}
pub struct ServerWorker {
    client: resp::Client,
    script: Vec<u8>,
    ttl: Vec<u8>,
}
impl Server {
    pub fn open(c: &Config, d: &Data, path: &Path, initialize: bool) -> Result<Self> {
        std::fs::create_dir_all(path).map_err(err)?;
        let program = c.server.as_ref().ok_or("server path required")?;
        let sock = TcpListener::bind("127.0.0.1:0").map_err(err)?;
        let port = sock.local_addr().map_err(err)?.port();
        drop(sock);
        let log = File::create(path.join("server.log")).map_err(err)?;
        let child = Command::new(program)
            .args([
                "--bind",
                "127.0.0.1",
                "--port",
                &port.to_string(),
                "--save",
                "",
                "--protected-mode",
                "yes",
                "--daemonize",
                "no",
                "--loglevel",
                "warning",
                "--io-threads",
                &c.io_threads.to_string(),
                "--hz",
                &(1000 / c.maintenance_ms.max(10)).clamp(1, 500).to_string(),
                "--appendonly",
                if c.mode == "durable" { "yes" } else { "no" },
                "--appendfsync",
                "always",
                "--no-appendfsync-on-rewrite",
                "no",
                "--auto-aof-rewrite-percentage",
                "0",
                "--maxmemory",
                "0",
                "--maxmemory-policy",
                "noeviction",
                "--dir",
            ])
            .arg(path)
            .stdin(Stdio::null())
            .stdout(Stdio::from(log.try_clone().map_err(err)?))
            .stderr(Stdio::from(log))
            .spawn()
            .map_err(err)?;
        let mut s = Self {
            child,
            address: format!("127.0.0.1:{port}"),
            script: Vec::new(),
            configuration: Value::Null,
        };
        let until = Instant::now() + Duration::from_secs(15);
        let mut client = loop {
            if let Ok(mut x) = resp::Client::connect(&s.address) {
                match x.execute(&[b"PING"]) {
                    Ok(reply) => {
                        ok(reply, b"PONG")?;
                        break x;
                    }
                    // AOF replay can accept a socket before it accepts commands.
                    // This is untimed startup admission, never a workload retry.
                    Err(e) if e.to_string().starts_with("LOADING ") => (),
                    Err(e) => return Err(format!("server startup PING: {e}")),
                }
            }
            if s.child.try_wait().map_err(err)?.is_some() || Instant::now() >= until {
                return Err("server did not become ready before the startup deadline".into());
            }
            std::thread::sleep(Duration::from_millis(10));
        };
        let mut config = serde_json::Map::new();
        let expected_io = c.io_threads.to_string();
        let expected_hz = (1000 / c.maintenance_ms.max(10)).clamp(1, 500).to_string();
        for (name, expected) in [
            ("appendonly", if c.mode == "durable" { "yes" } else { "no" }),
            ("appendfsync", "always"),
            ("no-appendfsync-on-rewrite", "no"),
            ("auto-aof-rewrite-percentage", "0"),
            ("maxmemory", "0"),
            ("maxmemory-policy", "noeviction"),
            ("io-threads", expected_io.as_str()),
            ("hz", expected_hz.as_str()),
        ] {
            let value = client.config_get(name).map_err(err)?;
            if value != expected {
                return Err(format!("effective {name}={value}, expected {expected}"));
            }
            config.insert(name.into(), json!(value));
        }
        let info = match client.execute(&[b"INFO", b"server"]).map_err(err)? {
            resp::Reply::Bulk(b) => String::from_utf8_lossy(b).into_owned(),
            _ => return Err("invalid INFO reply".into()),
        };
        let observed_pid = info
            .lines()
            .find_map(|line| line.strip_prefix("process_id:"))
            .and_then(|pid| pid.trim().parse::<u32>().ok());
        if observed_pid != Some(s.child.id()) {
            return Err(
                "server INFO process_id does not identify the child owned by this run".into(),
            );
        }
        config.insert("server_info".into(), json!(info));
        s.configuration = Value::Object(config);
        s.script = match client.execute(&[b"SCRIPT", b"LOAD", PAIR]).map_err(err)? {
            resp::Reply::Bulk(b) => b.to_vec(),
            _ => return Err("SCRIPT LOAD".into()),
        };
        if initialize {
            let ttl = c.ttl_ms.to_string();
            for chunk in (0..d.keys.len()).collect::<Vec<_>>().chunks(256) {
                client
                    .send_data(
                        d,
                        chunk,
                        true,
                        0,
                        c.workload.ttl().then_some(ttl.as_bytes()),
                        c.workload == Work::Tx2,
                    )
                    .map_err(err)?;
                for _ in chunk {
                    ok(client.read_reply().map_err(err)?, b"OK")?;
                }
            }
        }
        Ok(s)
    }
    pub fn clean_stop(&mut self) -> Result<()> {
        if let Some(status) = self.child.try_wait().map_err(err)? {
            return Err(format!(
                "server exited before requested clean shutdown: {status}"
            ));
        }
        {
            let mut client = resp::Client::connect(&self.address).map_err(err)?;
            let _ = client.execute(&[b"SHUTDOWN", b"NOSAVE"]);
            let status = self.child.wait().map_err(err)?;
            if !status.success() {
                return Err(format!("server clean shutdown failed {status}"));
            }
        }
        Ok(())
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
fn ok(reply: resp::Reply<'_>, wanted: &[u8]) -> Result<()> {
    if reply == resp::Reply::Simple(wanted) {
        Ok(())
    } else {
        Err(format!("unexpected response {reply:?}"))
    }
}
fn bytes(reply: resp::Reply<'_>, d: &Data, i: usize, required: bool, full: bool) -> Result<u64> {
    match reply {
        resp::Reply::Bulk(b) => checked_value(Some(b), d, i, required, full),
        resp::Reply::Nil => checked_value(None, d, i, required, full),
        _ => Err(format!("unexpected byte response {reply:?}")),
    }
}
impl Worker for ServerWorker {
    fn apply(
        &mut self,
        d: &Data,
        i: usize,
        write: bool,
        version: usize,
        full: bool,
        c: &Config,
    ) -> Result<u64> {
        match c.workload {
            Work::Read | Work::TtlRead => bytes(
                self.client.execute(&[b"GET", &d.keys[i]]).map_err(err)?,
                d,
                i,
                true,
                full,
            ),
            Work::Mixed20 | Work::Mixed50 if !write => bytes(
                self.client.execute(&[b"GET", &d.keys[i]]).map_err(err)?,
                d,
                i,
                true,
                full,
            ),
            Work::Miss => {
                if self.client.execute(&[b"GET", &d.absent[i]]).map_err(err)? == resp::Reply::Nil {
                    Ok(0)
                } else {
                    Err("false hit".into())
                }
            }
            Work::Write | Work::ChangingWrite | Work::Mixed20 | Work::Mixed50 => {
                ok(
                    self.client
                        .execute(&[b"SET", &d.keys[i], d.value(i, version)])
                        .map_err(err)?,
                    b"OK",
                )?;
                Ok(0)
            }
            Work::Churn => {
                let v = bytes(
                    self.client.execute(&[b"GETDEL", &d.keys[i]]).map_err(err)?,
                    d,
                    i,
                    false,
                    full,
                )?;
                ok(
                    self.client
                        .execute(&[b"SET", &d.keys[i], d.value(i, version), b"PX", &self.ttl])
                        .map_err(err)?,
                    b"OK",
                )?;
                Ok(v)
            }
            Work::Tx2 => match self
                .client
                .execute(&[
                    b"EVALSHA",
                    &self.script,
                    b"2",
                    &d.keys[i],
                    &d.keys[(i + 1) % d.keys.len()],
                ])
                .map_err(err)?
            {
                resp::Reply::Integer(v) => Ok(v as u64),
                r => Err(format!("invalid transaction reply {r:?}")),
            },
        }
    }
    fn batch(&mut self, d: &Data, indices: &[usize], write: bool, full: bool) -> Result<u64> {
        self.client
            .send_data(d, indices, write, 1, None, false)
            .map_err(err)?;
        let mut sum = 0u64;
        for i in indices {
            let r = self.client.read_reply().map_err(err)?;
            if write {
                ok(r, b"OK")?;
            } else {
                sum = sum.wrapping_add(bytes(r, d, *i, true, full)?);
            }
        }
        Ok(sum)
    }
}
impl Backend for Server {
    type Worker<'a> = ServerWorker;
    fn worker(&self, c: &Config) -> Result<ServerWorker> {
        Ok(ServerWorker {
            client: resp::Client::connect(&self.address).map_err(err)?,
            script: self.script.clone(),
            ttl: c.ttl_ms.to_string().into_bytes(),
        })
    }
    fn maintain(&self) -> Result<()> {
        Ok(())
    }
    fn snapshot(&self, d: &Data, c: &Config) -> Result<Vec<Vec<u8>>> {
        let mut client = resp::Client::connect(&self.address).map_err(err)?;
        let mut values = Vec::with_capacity(d.keys.len());
        for ids in (0..d.keys.len()).collect::<Vec<_>>().chunks(256) {
            client
                .send_data(d, ids, false, 0, None, false)
                .map_err(err)?;
            for _ in ids {
                let b = match client.read_reply().map_err(err)? {
                    resp::Reply::Bulk(b) => b.to_vec(),
                    _ => return Err("missing final server key".into()),
                };
                if c.workload == Work::Tx2 {
                    let n = std::str::from_utf8(&b)
                        .map_err(err)?
                        .parse::<i64>()
                        .map_err(err)?;
                    values.push(n.to_le_bytes().to_vec());
                } else {
                    values.push(b);
                }
            }
        }
        Ok(values)
    }
    fn pid(&self) -> Option<u32> {
        Some(self.child.id())
    }
    fn configuration(&self) -> Value {
        self.configuration.clone()
    }
}

pub struct Generator;
pub struct GeneratorWorker;
impl Worker for GeneratorWorker {
    fn apply(
        &mut self,
        d: &Data,
        i: usize,
        write: bool,
        _version: usize,
        _full: bool,
        c: &Config,
    ) -> Result<u64> {
        Ok(
            if matches!(c.workload, Work::Write | Work::ChangingWrite)
                || (matches!(c.workload, Work::Mixed20 | Work::Mixed50) && write)
            {
                0
            } else {
                d.fingerprints[i][0]
            },
        )
    }
}
impl Backend for Generator {
    type Worker<'a> = GeneratorWorker;
    fn worker(&self, _: &Config) -> Result<GeneratorWorker> {
        Ok(GeneratorWorker)
    }
    fn maintain(&self) -> Result<()> {
        Ok(())
    }
    fn snapshot(&self, _: &Data, _: &Config) -> Result<Vec<Vec<u8>>> {
        Ok(Vec::new())
    }
}
