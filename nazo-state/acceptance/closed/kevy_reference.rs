use kevy_embedded::{AppendFsync, Config, ExpireStats, KevyError, KevyResult, Store};
use std::path::Path;
use std::time::Duration;

/// Kevy 7.0.0 reference using its shortest public operation paths.
///
/// Manual maintenance removes the implicit reaper thread. TTL checks still
/// read the current clock: kevy-embedded deliberately disables cached clocks
/// in `shard::build_keyspaces`. Call `maintain` for physical reclamation.
pub struct Kevy {
    pub store: Store,
    single_shard: bool,
}

impl Kevy {
    pub fn memory(shards: usize) -> KevyResult<Self> {
        let config = Config::default()
            .with_shards(shards)
            .with_ttl_reaper_manual();
        Ok(Self {
            store: Store::open(config)?,
            single_shard: shards == 1,
        })
    }

    /// Every successful write waits for fsync. A fresh benchmark directory
    /// avoids reusing a legacy V1 log or silently mixing datasets.
    pub fn durable(dir: &Path, shards: usize) -> KevyResult<Self> {
        let config = Config::default()
            .with_shards(shards)
            .with_ttl_reaper_manual()
            .with_persist(dir)
            .with_appendfsync(AppendFsync::Always);
        Ok(Self {
            store: Store::open(config)?,
            single_shard: shards == 1,
        })
    }

    #[inline]
    pub fn with_value<R>(&self, key: &[u8], f: impl FnOnce(Option<&[u8]>) -> R) -> KevyResult<R> {
        self.store.get_with(key, f)
    }

    #[inline]
    pub fn get(&self, key: &[u8]) -> KevyResult<Option<Vec<u8>>> {
        self.store.get(key)
    }

    #[inline]
    pub fn set(&self, key: &[u8], value: &[u8]) -> KevyResult<()> {
        self.store.set(key, value).map(|_| ())
    }

    #[inline]
    pub fn set_ttl(&self, key: &[u8], value: &[u8], ttl: Duration) -> KevyResult<()> {
        self.store.set_with_ttl(key, value, ttl).map(|_| ())
    }

    #[inline]
    pub fn insert_if_absent(&self, key: &[u8], value: &[u8]) -> KevyResult<bool> {
        self.store.setnx(key, value)
    }

    #[inline]
    pub fn take(&self, key: &[u8]) -> KevyResult<Option<Vec<u8>>> {
        self.store.getdel(key)
    }

    #[inline]
    pub fn increment(&self, key: &[u8], delta: i64) -> KevyResult<i64> {
        self.store.incr_by(key, delta)
    }

    /// Successful-path memory transaction for the shared +1/-1 workload.
    /// `atomic` addresses shard zero, so it is correct only with one shard.
    #[inline]
    pub fn increment_pair(&self, first: &[u8], second: &[u8]) -> KevyResult<i64> {
        if self.single_shard {
            self.store.atomic(|tx| {
                let value = tx.incr_by(first, 1)?;
                tx.incr_by(second, -1)?;
                Ok(value)
            })
        } else {
            self.store.atomic_all_shards(|tx| {
                let value = tx.incr_by(first, 1)?;
                tx.incr_by(second, -1)?;
                Ok(value)
            })
        }
    }

    pub fn ttl_ms(&self, key: &[u8]) -> i64 {
        self.store.ttl_ms(key)
    }

    pub fn maintain(&self) -> ExpireStats {
        let stats = self.store.tick();
        // The core records every expiration for serving-layer consumers.
        // This core+persist benchmark has no index, WATCH or notification
        // consumer; discard its handled events within measured maintenance.
        self.store
            .for_each_shard(|store| drop(store.take_expired_keys()));
        stats
    }

    pub fn sync(&self) -> KevyResult<()> {
        self.store.fsync_aof()
    }
}

/// A reusable per-worker request for the combined atomic NX + TTL command.
///
/// Kevy has no direct `setnx_with_ttl` public method. Using one dispatch is
/// necessary; two separate setnx/expire operations would weaken semantics.
/// Arguments and reply capacity are reused after warm-up.
pub struct NxTtl {
    args: [Vec<u8>; 6],
    reply: Vec<u8>,
}

impl NxTtl {
    pub fn new(ttl: Duration) -> Self {
        assert!(
            ttl.as_millis() > 0,
            "benchmark TTL must be positive milliseconds"
        );
        Self {
            args: [
                b"SET".to_vec(),
                Vec::new(),
                Vec::new(),
                b"NX".to_vec(),
                b"PX".to_vec(),
                ttl.as_millis().to_string().into_bytes(),
            ],
            reply: Vec::with_capacity(128),
        }
    }

    pub fn execute(&mut self, store: &Kevy, key: &[u8], value: &[u8]) -> KevyResult<bool> {
        self.args[1].clear();
        self.args[1].extend_from_slice(key);
        self.args[2].clear();
        self.args[2].extend_from_slice(value);
        self.reply.clear();
        store.store.dispatch_argv(&self.args, &mut self.reply);
        match self.reply.as_slice() {
            b"+OK\r\n" => Ok(true),
            b"$-1\r\n" => Ok(false),
            other => Err(KevyError::Protocol(
                String::from_utf8_lossy(other).into_owned(),
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn direct_semantics_and_atomic_combined_ttl() {
        let store = Kevy::memory(8).unwrap();
        assert!(store.insert_if_absent(b"a", b"v").unwrap());
        assert!(!store.insert_if_absent(b"a", b"x").unwrap());
        assert_eq!(store.with_value(b"a", |v| v.unwrap()[0]).unwrap(), b'v');
        assert_eq!(store.take(b"a").unwrap(), Some(b"v".to_vec()));
        assert_eq!(store.take(b"a").unwrap(), None);
        assert_eq!(store.increment(b"counter", 4).unwrap(), 4);
        assert_eq!(store.increment(b"counter", -2).unwrap(), 2);
        let mut nx = NxTtl::new(Duration::from_secs(60));
        assert!(nx.execute(&store, b"a", b"ttl").unwrap());
        assert!(!nx.execute(&store, b"a", b"changed").unwrap());
        assert!(store.ttl_ms(b"a") > 0);
        assert_eq!(store.get(b"a").unwrap(), Some(b"ttl".to_vec()));
    }

    #[test]
    fn one_consumer() {
        let store = Kevy::memory(8).unwrap();
        store.set(b"a", b"v").unwrap();
        let winners = std::thread::scope(|s| {
            let handles: Vec<_> = (0..16)
                .map(|_| s.spawn(|| store.take(b"a").unwrap().is_some()))
                .collect();
            handles
                .into_iter()
                .map(|h| usize::from(h.join().unwrap()))
                .sum::<usize>()
        });
        assert_eq!(winners, 1);
    }

    #[test]
    fn maintenance_drains_expiry_events_across_all_shards() {
        let store = Kevy::memory(8).unwrap();
        // Use the public shard visitor to exercise every shard's queue.
        store.store.for_each_shard(|shard| {
            shard.getset(b"expired", b"v".to_vec()).unwrap();
            assert!(shard.expire(b"expired", Duration::from_millis(1)));
        });
        std::thread::sleep(Duration::from_millis(2));
        store.store.for_each_shard(|shard| {
            assert!(shard.getdel(b"expired").unwrap().is_none());
            assert!(shard.has_expired_keys());
        });

        store.maintain();

        store.store.for_each_shard(|shard| {
            assert!(shard.take_expired_keys().is_empty());
            assert!(shard.getdel(b"expired").unwrap().is_none());
        });
    }

    #[test]
    fn pair_transaction_routes_single_and_multiple_shards() {
        for shards in [1, 8] {
            let store = Kevy::memory(shards).unwrap();
            let keys: Vec<_> = (0..64).map(|i| format!("pair-{i}").into_bytes()).collect();
            for key in &keys {
                store.set(key, b"0").unwrap();
            }
            for pair in keys.as_chunks::<2>().0 {
                assert_eq!(store.increment_pair(&pair[0], &pair[1]).unwrap(), 1);
            }
            let mut sum = 0i64;
            for (index, key) in keys.iter().enumerate() {
                let bytes = store.get(key).unwrap().unwrap();
                let value = std::str::from_utf8(&bytes).unwrap().parse::<i64>().unwrap();
                // A zero sum alone could miss writes routed to the wrong shard.
                assert_eq!(value, if index.is_multiple_of(2) { 1 } else { -1 });
                sum += value;
            }
            assert_eq!(sum, 0);
        }
    }
}
