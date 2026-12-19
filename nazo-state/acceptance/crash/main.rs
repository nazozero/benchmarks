//! Process-crash acknowledgment witness; this program has no timing workload.
#[path = "../closed/config.rs"]
#[allow(dead_code)]
mod config;
#[path = "../closed/kevy_reference.rs"]
#[allow(dead_code)]
mod kevy_reference;
#[path = "../closed/resp.rs"]
#[allow(dead_code)]
mod resp;

use nazo_state::DurableStore;
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::Write;
use std::path::PathBuf;
use std::time::{Duration, Instant};

type Result<T> = std::result::Result<T, String>;
const KEYS: usize = 32;
const PAYLOAD_BYTES: usize = 256;
type Key = [u8; 16];

fn error(e: impl std::fmt::Display) -> String {
    e.to_string()
}

struct Options {
    mode: String,
    engine: String,
    directory: PathBuf,
    ledger: Option<PathBuf>,
    address: Option<String>,
    server_pid: Option<u32>,
}

impl Options {
    fn parse() -> Result<Self> {
        let mut args = std::env::args().skip(1);
        let mode = args.next().ok_or("expected writer or recover")?;
        let mut options = Self {
            mode,
            engine: String::new(),
            directory: PathBuf::new(),
            ledger: None,
            address: None,
            server_pid: None,
        };
        while let Some(name) = args.next() {
            let value = args.next().ok_or_else(|| format!("missing {name} value"))?;
            match name.as_str() {
                "--engine" => options.engine = value,
                "--directory" => options.directory = value.into(),
                "--ledger" => options.ledger = Some(value.into()),
                "--address" => options.address = Some(value),
                "--server-pid" => options.server_pid = Some(value.parse().map_err(error)?),
                _ => return Err(format!("unknown option {name}")),
            }
        }
        if !["writer", "recover"].contains(&options.mode.as_str())
            || !["nazo", "kevy", "redis", "valkey"].contains(&options.engine.as_str())
            || options.directory.as_os_str().is_empty()
        {
            return Err("invalid mode, engine or directory".into());
        }
        if matches!(options.engine.as_str(), "redis" | "valkey")
            && (options.address.is_none() || options.server_pid.is_none())
        {
            return Err("server address and owned child PID are required".into());
        }
        if options.mode == "recover" && options.ledger.is_none() {
            return Err("recovery requires the acknowledged-prefix ledger".into());
        }
        Ok(options)
    }
}

#[expect(
    clippy::large_enum_variant,
    reason = "Keep the benchmark backend inline without an extra allocation or indirection"
)]
enum Backend {
    Nazo(DurableStore),
    Kevy(kevy_reference::Kevy),
    Server(resp::Client),
}

impl Backend {
    fn open(options: &Options) -> Result<(Self, Value)> {
        match options.engine.as_str() {
            "nazo" => Ok((
                Self::Nazo(DurableStore::open_with_shards(&options.directory, 256).map_err(error)?),
                json!({"engine":"nazo", "shards":256, "sync":"DurableStore successful insert"}),
            )),
            "kevy" => Ok((
                Self::Kevy(kevy_reference::Kevy::durable(&options.directory, 256).map_err(error)?),
                json!({"engine":"kevy", "version":"7.0.0", "shards":256, "sync":"AppendFsync::Always"}),
            )),
            _ => {
                // Startup connection retries are allowed before any mutation.
                // There are no write retries, reconnects or final sync in writer.
                let until = Instant::now() + Duration::from_secs(30);
                let mut client = loop {
                    match resp::Client::connect(options.address.as_ref().unwrap()) {
                        Ok(mut client) => match client.execute(&[b"PING"]) {
                            Ok(resp::Reply::Simple(b"PONG")) => break client,
                            Ok(reply) => return Err(format!("unexpected startup reply {reply:?}")),
                            Err(e)
                                if e.to_string().starts_with("LOADING ")
                                    && Instant::now() < until => {}
                            Err(e) => return Err(error(e)),
                        },
                        Err(e) if Instant::now() >= until => return Err(error(e)),
                        Err(_) => (),
                    }
                    std::thread::sleep(Duration::from_millis(10));
                };
                let info = match client.execute(&[b"INFO", b"server"]).map_err(error)? {
                    resp::Reply::Bulk(bytes) => String::from_utf8(bytes.to_vec()).map_err(error)?,
                    reply => return Err(format!("invalid INFO response {reply:?}")),
                };
                let pid = info
                    .lines()
                    .find_map(|line| line.strip_prefix("process_id:")?.trim().parse::<u32>().ok());
                if pid != options.server_pid {
                    return Err("connection is not the controller-owned server child".into());
                }
                let mut settings = serde_json::Map::new();
                for (name, expected) in [
                    ("appendonly", "yes"),
                    ("appendfsync", "always"),
                    ("no-appendfsync-on-rewrite", "no"),
                    ("auto-aof-rewrite-percentage", "0"),
                    ("maxmemory", "0"),
                    ("maxmemory-policy", "noeviction"),
                ] {
                    let value = client.config_get(name).map_err(error)?;
                    if value != expected {
                        return Err(format!("effective {name}={value}; expected {expected}"));
                    }
                    settings.insert(name.into(), json!(value));
                }
                let actual_directory = client.config_get("dir").map_err(error)?;
                if std::fs::canonicalize(&actual_directory).map_err(error)?
                    != std::fs::canonicalize(&options.directory).map_err(error)?
                {
                    return Err(
                        "server data directory differs from the owned case directory".into(),
                    );
                }
                settings.insert("dir".into(), json!(actual_directory));
                settings.insert("server_info".into(), json!(info));
                settings.insert("verified_pid".into(), json!(pid));
                Ok((Self::Server(client), Value::Object(settings)))
            }
        }
    }

    fn put(&mut self, key: Key, value: Vec<u8>) -> Result<()> {
        match self {
            Self::Nazo(store) => {
                store.insert(key.to_vec(), value).map_err(error)?;
            }
            Self::Kevy(store) => store.set(&key, &value).map_err(error)?,
            Self::Server(client) => match client.execute(&[b"SET", &key, &value]).map_err(error)? {
                resp::Reply::Simple(b"OK") => (),
                reply => return Err(format!("write was not acknowledged: {reply:?}")),
            },
        }
        Ok(())
    }

    fn get(&mut self, key: Key) -> Result<Option<Vec<u8>>> {
        match self {
            Self::Nazo(store) => store
                .read(&key, |value| value.map(<[u8]>::to_vec))
                .map_err(error),
            Self::Kevy(store) => store.get(&key).map_err(error),
            Self::Server(client) => match client.execute(&[b"GET", &key]).map_err(error)? {
                resp::Reply::Bulk(bytes) => Ok(Some(bytes.to_vec())),
                resp::Reply::Nil => Ok(None),
                reply => Err(format!("invalid recovered value {reply:?}")),
            },
        }
    }
}

fn key(index: usize) -> Key {
    let mut key = *b"crashkey00000000";
    key[8..].copy_from_slice(&(index as u64).to_le_bytes());
    key
}

fn mix(mut value: u64) -> u64 {
    value = (value ^ (value >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    value = (value ^ (value >> 27)).wrapping_mul(0x94d049bb133111eb);
    value ^ (value >> 31)
}

fn checksum(bytes: &[u8]) -> u64 {
    bytes.iter().fold(0xcbf29ce484222325, |sum, byte| {
        (sum ^ u64::from(*byte)).wrapping_mul(0x100000001b3)
    })
}

fn payload(index: usize, sequence: u64) -> Vec<u8> {
    let mut value = vec![0; PAYLOAD_BYTES];
    value[..8].copy_from_slice(b"NZCRSH08");
    value[8..16].copy_from_slice(&(index as u64).to_le_bytes());
    value[16..24].copy_from_slice(&sequence.to_le_bytes());
    let mut state = sequence ^ (index as u64).rotate_left(17);
    for chunk in value[24..PAYLOAD_BYTES - 8].chunks_mut(8) {
        state = mix(state.wrapping_add(0x9e3779b97f4a7c15));
        chunk.copy_from_slice(&state.to_le_bytes()[..chunk.len()]);
    }
    let digest = checksum(&value[..PAYLOAD_BYTES - 8]);
    value[PAYLOAD_BYTES - 8..].copy_from_slice(&digest.to_le_bytes());
    value
}

#[derive(Deserialize)]
struct Ledger {
    acknowledged_count: u64,
    last_by_key: [u64; KEYS],
}

fn verify_value(
    index: usize,
    expected: u64,
    maximum_sequence: u64,
    value: Option<Vec<u8>>,
) -> Result<Value> {
    match value {
        None if expected == 0 => Ok(json!({
            "key":index,"acknowledged_sequence":expected,"recovered_sequence":null
        })),
        None => Err(format!(
            "acknowledged key {index} missing; sequence {expected}"
        )),
        Some(value) => {
            if value.len() != PAYLOAD_BYTES {
                return Err(format!("wrong recovered payload length for key {index}"));
            }
            let sequence = u64::from_le_bytes(value[16..24].try_into().unwrap());
            if sequence == 0
                || (sequence - 1) % KEYS as u64 != index as u64
                || sequence < expected
                || sequence > maximum_sequence
            {
                return Err(format!(
                    "key {index} recovered sequence {sequence}; acknowledged {expected}"
                ));
            }
            if value != payload(index, sequence) {
                return Err(format!(
                    "full-byte payload/checksum mismatch for key {index}"
                ));
            }
            Ok(json!({
                "key":index,"acknowledged_sequence":expected,
                "recovered_sequence":sequence,
                "payload_checksum":format!("{:016x}", checksum(&value[..PAYLOAD_BYTES - 8]))
            }))
        }
    }
}

fn recover(mut backend: Backend, configuration: Value, options: &Options) -> Result<()> {
    let ledger: Ledger =
        serde_json::from_slice(&std::fs::read(options.ledger.as_ref().unwrap()).map_err(error)?)
            .map_err(error)?;
    let mut recovered = Vec::with_capacity(KEYS);
    for index in 0..KEYS {
        let first = index as u64 + 1;
        let expected = if ledger.acknowledged_count < first {
            0
        } else {
            first + ((ledger.acknowledged_count - first) / KEYS as u64) * KEYS as u64
        };
        if expected != ledger.last_by_key[index] {
            return Err("ledger is not the recorded contiguous ACK prefix".into());
        }
        recovered.push(verify_value(
            index,
            expected,
            ledger.acknowledged_count.saturating_add(1),
            backend.get(key(index))?,
        )?);
    }
    println!(
        "{}",
        json!({"verified":true,"engine":options.engine,"keys":KEYS,
            "payload_bytes":PAYLOAD_BYTES,"acknowledged_count":ledger.acknowledged_count,
            "configuration":configuration,"recovered":recovered})
    );
    Ok(())
}

fn main() -> Result<()> {
    let options = Options::parse()?;
    let (mut backend, configuration) = Backend::open(&options)?;
    if options.mode == "recover" {
        return recover(backend, configuration, &options);
    }
    let mut stdout = std::io::stdout().lock();
    writeln!(stdout, "READY {configuration}").map_err(error)?;
    stdout.flush().map_err(error)?;
    for sequence in 1..=u64::MAX {
        let index = ((sequence - 1) % KEYS as u64) as usize;
        backend.put(key(index), payload(index, sequence))?;
        // Only a successful synchronous operation can reach this flushed ACK.
        // The controller SIGKILLs this owner/server: there is no graceful close.
        let line = format!("ACK {index} {sequence}\n");
        stdout.write_all(line.as_bytes()).map_err(error)?;
        stdout.flush().map_err(error)?;
    }
    Err("sequence space exhausted".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn oracle_rejects_missing_or_stale_acknowledged_values() {
        assert!(verify_value(0, 1, 1, None).is_err());
        assert!(verify_value(0, 33, 33, Some(payload(0, 1))).is_err());
        assert!(verify_value(0, 0, 0, None).is_ok());
    }

    #[test]
    fn oracle_rejects_payload_corruption_and_truncation() {
        let mut corrupt = payload(0, 33);
        corrupt[127] ^= 1;
        assert!(verify_value(0, 33, 33, Some(corrupt)).is_err());
        let mut truncated = payload(0, 33);
        truncated.pop();
        assert!(verify_value(0, 33, 33, Some(truncated)).is_err());
    }

    #[test]
    fn oracle_rejects_another_keys_valid_payload() {
        assert!(verify_value(0, 1, 2, Some(payload(1, 2))).is_err());
    }

    #[test]
    fn oracle_rejects_phantom_future_beyond_the_single_inflight_write() {
        // A contiguous global ACK prefix ending at 32 permits at most sequence 33.
        // A valid key-zero payload for sequence 65 was never issued at that boundary.
        assert!(verify_value(0, 1, 33, Some(payload(0, 65))).is_err());
    }

    #[test]
    fn oracle_accepts_a_later_unacknowledged_complete_value() {
        let recovered = verify_value(0, 1, 33, Some(payload(0, 33))).unwrap();
        assert_eq!(recovered["recovered_sequence"], 33);
        assert!(verify_value(17, 0, 18, Some(payload(17, 18))).is_ok());
    }
}
