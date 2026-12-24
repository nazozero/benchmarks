//! Deterministic RESP2 P1 working-set client. One independent stream per connection.
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::{Arc, Barrier, OnceLock};
use std::time::{Duration, Instant};

struct Stream(u64);
impl Stream {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e3779b97f4a7c15);
        let mut x = self.0;
        x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
        x ^ (x >> 31)
    }
    fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }
    fn key(&mut self, n: u64, hot: bool) -> u64 {
        if !hot {
            return self.next() & (n - 1);
        }
        // Proposal P(k) proportional to log(1+1/k). Correct to 1/k by rejection.
        loop {
            let k = (self.unit() * ((n + 1) as f64).ln()).exp().floor();
            if k <= n as f64 && self.unit() * k * (1. / k).ln_1p() <= std::f64::consts::LN_2 {
                return (k as u64 - 1).wrapping_mul(0x9e3779b97f4a7c15) & (n - 1);
            }
        }
    }
}
const GET: &[u8] = b"*2\r\n$3\r\nGET\r\n$8\r\n";
const SET: &[u8] = b"*3\r\n$3\r\nSET\r\n$8\r\n";
fn request(
    req: &mut [u8; 1100],
    key: &mut [u8; 8],
    value: &mut [u8; 1024],
    index: u64,
    write: bool,
) -> usize {
    write!(&mut key[..], "{index:08x}").unwrap();
    value[..8].copy_from_slice(key);
    let mut buf = &mut req[..];
    buf.write_all(if write { SET } else { GET }).unwrap();
    buf.write_all(key).unwrap();
    if write {
        buf.write_all(b"\r\n$1024\r\n").unwrap();
        buf.write_all(value).unwrap();
    }
    buf.write_all(b"\r\n").unwrap();
    1100 - buf.len()
}
fn validate_value(reply: &[u8], key: &[u8; 8], mix: bool) {
    assert_eq!(&reply[..7], b"$1024\r\n");
    assert_eq!(&reply[7..15], key);
    assert!(reply[15] == b'0' || (mix && reply[15] == b'1'));
    assert!(&reply[16..1031] == &[b'x'; 1015], "corrupt payload");
    assert_eq!(&reply[1031..], b"\r\n");
}

// Untimed phases only. A worker owns a disjoint range and drains each
// bounded batch before sending the next one.
const DEPTH: usize = 256;

fn transfer(
    sock: &mut (impl Read + Write),
    range: std::ops::Range<u64>,
    load: bool,
    mix: bool,
) -> (u64, u64) {
    let mut req = [0; 1100];
    let mut value = [b'x'; 1024];
    value[8] = b'0';
    let mut keys = [[0; 8]; DEPTH];
    // Only the key and its echo in the payload vary. Build the frames once
    // per worker, including the 1 KiB filler, and patch the two eight-byte fields.
    let stride = request(&mut req, &mut keys[0], &mut value, 0, load);
    let mut send = req[..stride].repeat(DEPTH);
    let key_start = GET.len();
    let echo_start = if load { stride - value.len() - 2 } else { 0 };
    let width = if load { 5 } else { 1033 };
    let mut recv = vec![0; DEPTH * width];
    let (mut checked, mut changed) = (0, 0);
    for base in range.clone().step_by(DEPTH) {
        let count = (range.end - base).min(DEPTH as u64) as usize;
        for (j, key) in keys[..count].iter_mut().enumerate() {
            let index = base + j as u64;
            write!(&mut key[..], "{index:08x}").unwrap();
            let frame = &mut send[j * stride..(j + 1) * stride];
            frame[key_start..key_start + 8].copy_from_slice(key);
            if load {
                frame[echo_start..echo_start + 8].copy_from_slice(key);
            }
        }
        sock.write_all(&send[..count * stride]).unwrap();
        let replies = &mut recv[..count * width];
        sock.read_exact(replies).unwrap();
        for (key, reply) in keys[..count].iter().zip(replies.chunks_exact(width)) {
            if load {
                assert_eq!(reply, b"+OK\r\n");
            } else {
                validate_value(reply, key, mix);
                changed += u64::from(reply[15] == b'1');
            }
            checked += 1;
        }
    }
    (checked, changed)
}

fn partition(n: u64, workers: u64, i: u64) -> std::ops::Range<u64> {
    n * i / workers..n * (i + 1) / workers
}

fn bulk(port: u16, n: u64, workers: u64, load: bool, mix: bool) {
    assert!((1..=8).contains(&workers) && workers <= n);
    let start = Instant::now();
    let mut handles = Vec::new();
    for i in 0..workers {
        let range = partition(n, workers, i);
        handles.push(std::thread::spawn(move || {
            let timeout = Duration::from_secs(30);
            let mut sock =
                TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), timeout).unwrap();
            sock.set_nodelay(true).unwrap();
            sock.set_read_timeout(Some(timeout)).unwrap();
            sock.set_write_timeout(Some(timeout)).unwrap();
            transfer(&mut sock, range, load, mix)
        }));
    }
    let (mut checked, mut changed) = (0, 0);
    for handle in handles {
        let (count, writes) = handle.join().unwrap();
        checked += count;
        changed += writes;
    }
    assert_eq!(checked, n);
    println!("{{\"checked\":{checked},\"changed\":{changed},\"workers\":{workers},\"depth\":{DEPTH},\"elapsed_ns\":{}}}",start.elapsed().as_nanos());
}

fn main() {
    let a: Vec<_> = std::env::args().collect();
    let port: u16 = a[1].parse().unwrap();
    let duration = Duration::from_secs(a[2].parse().unwrap());
    let clients: usize = a[3].parse().unwrap();
    let n: u64 = a[4].parse().unwrap();
    assert!(n.is_power_of_two() && n <= 1 << 32);
    let mix = a[5] == "MIX";
    let hot = a[5] == "HOT";
    let seed: u64 = a[6].parse().unwrap();
    match a[7].as_str() {
        "preload" | "verify" => return bulk(port, n, clients as u64, a[7] == "preload", mix),
        "measure" | "warmup" => (),
        _ => panic!("unknown phase"),
    }
    let measured = a[7] == "measure";
    let per = if mix { 20 } else { 1 };
    let ready = Arc::new(Barrier::new(clients));
    let start = Arc::new(OnceLock::new());
    let mut workers = Vec::new();
    for i in 0..clients {
        let mut sock = TcpStream::connect(("127.0.0.1", port)).unwrap();
        sock.set_nodelay(true).unwrap();
        sock.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        sock.set_write_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let ready = ready.clone();
        let start = start.clone();
        workers.push(std::thread::spawn(move || {
            let mut rng = Stream(seed ^ ((i as u64) << 32) ^ ((measured as u64) << 63));
            let mut hist = BTreeMap::<u64, u64>::new();
            let mut cycles = 0u64;
            let mut req = [b'x'; 1100];
            let mut reply = [0u8; 1033];
            let mut key = [0u8; 8];
            let mut value = [b'x'; 1024];
            value[8] = if measured { b'1' } else { b'0' };
            ready.wait();
            let t = *start.get_or_init(Instant::now);
            while t.elapsed() < duration {
                for j in 0..per {
                    let write = mix && j == i as u64 % 20;
                    let index = rng.key(n, hot);
                    let len = request(&mut req, &mut key, &mut value, index, write);
                    let sent = Instant::now();
                    sock.write_all(&req[..len]).unwrap();
                    sock.read_exact(&mut reply[..if write { 5 } else { 1033 }])
                        .unwrap();
                    let us = (sent.elapsed().as_nanos() + 999) / 1000;
                    if write {
                        assert_eq!(&reply[..5], b"+OK\r\n");
                    } else {
                        validate_value(&reply, &key, mix && measured);
                    }
                    *hist.entry(us as u64).or_default() += 1;
                }
                cycles += 1;
            }
            assert!(cycles > 0);
            (cycles, t.elapsed(), hist)
        }));
    }
    let mut histogram = BTreeMap::<u64, u64>::new();
    let mut cycles = 0;
    let mut elapsed = Duration::ZERO;
    for worker in workers {
        let (n, d, h) = worker.join().unwrap();
        cycles += n;
        elapsed = elapsed.max(d);
        for (time, count) in h {
            *histogram.entry(time).or_default() += count;
        }
    }
    let bins: Vec<_> = histogram.into_iter().map(|(k, v)| [k, v]).collect();
    println!("{{\"clients\":{},\"cycles\":{},\"count\":{},\"requests\":{},\"elapsed_ns\":{},\"histogram\":{:?}}}",clients,cycles,cycles*per,cycles*per,elapsed.as_nanos(),bins);
}
#[test]
fn distribution() {
    let mut r = Stream(2026);
    for hot in [false, true] {
        let mut hits = [0; 128];
        for _ in 0..100000 {
            hits[r.key(128, hot) as usize] += 1;
        }
        assert!(hits.iter().all(|&x| x > 0));
        if hot {
            assert!((17000..20000).contains(&hits[0]));
        } else {
            assert!(hits.iter().all(|&x| (600..1000).contains(&x)));
        }
    }
}

#[test]
fn framing() {
    let mut req = [0; 1100];
    let mut key = [0; 8];
    let mut value = [b'x'; 1024];
    value[8] = b'1';
    let n = request(&mut req, &mut key, &mut value, 255, false);
    assert_eq!(&req[..n], b"*2\r\n$3\r\nGET\r\n$8\r\n000000ff\r\n");
    let n = request(&mut req, &mut key, &mut value, 4096, true);
    let wire = format!(
        "*3\r\n$3\r\nSET\r\n$8\r\n00001000\r\n$1024\r\n000010001{}\r\n",
        "x".repeat(1015)
    );
    assert_eq!(&req[..n], wire.as_bytes());
}

#[cfg(test)]
mod pipeline {
    use super::*;
    struct Wire<'a> {
        input: &'a [u8],
        batches: Vec<Vec<u8>>,
    }
    impl Read for Wire<'_> {
        fn read(&mut self, b: &mut [u8]) -> std::io::Result<usize> {
            let len = b.len().min(137);
            self.input.read(&mut b[..len])
        }
    }
    impl Write for Wire<'_> {
        fn write(&mut self, b: &[u8]) -> std::io::Result<usize> {
            self.batches.push(b.to_vec());
            Ok(b.len())
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }
    fn reply(i: u64, marker: u8) -> Vec<u8> {
        format!("$1024\r\n{i:08x}{marker}{}\r\n", "x".repeat(1015)).into_bytes()
    }
    #[test]
    fn full_coverage() {
        for workers in 1..=8 {
            assert!((0..workers)
                .flat_map(|i| partition(4096, workers, i))
                .eq(0..4096));
        }
        let replies = b"+OK\r\n".repeat(257);
        let mut sock = Wire {
            input: &replies,
            batches: vec![],
        };
        assert_eq!(transfer(&mut sock, 5..262, true, false), (257, 0));
        assert_eq!(sock.batches.len(), 2);
        let mut original = [0; 1100];
        let mut key = [0; 8];
        let mut value = [b'x'; 1024];
        value[8] = b'0';
        for (i, frame) in sock.batches[0].chunks_exact(sock.batches[1].len()).enumerate() {
            let n = request(&mut original, &mut key, &mut value, 5 + i as u64, true);
            assert_eq!(frame, &original[..n]);
        }
        assert_eq!(sock.batches[0].len(), 256 * sock.batches[1].len());
        assert_eq!(
            sock.batches[1],
            format!(
                "*3\r\n$3\r\nSET\r\n$8\r\n00000105\r\n$1024\r\n000001050{}\r\n",
                "x".repeat(1015)
            )
            .as_bytes()
        );
        let data: Vec<_> = (5..262).flat_map(|i| reply(i, (i % 2) as u8)).collect();
        let mut sock = Wire {
            input: &data,
            batches: vec![],
        };
        assert_eq!(transfer(&mut sock, 5..262, false, true), (257, 129));
        assert!(sock.input.is_empty());
        assert_eq!(sock.batches[1], b"*2\r\n$3\r\nGET\r\n$8\r\n00000105\r\n");
    }
    #[test]
    fn fail_closed() {
        let mut corrupt = reply(0, 0);
        corrupt[1030] = b'y';
        for (data, load) in [
            (corrupt, false),
            (reply(1, 0), false),
            (reply(0, 1), false),
            (reply(0, 0)[..1032].to_vec(), false),
            (b"$-1\r\n".to_vec(), false),
            (b"-NO\r\n".to_vec(), true),
        ] {
            assert!(std::panic::catch_unwind(|| {
                transfer(
                    &mut Wire {
                        input: &data,
                        batches: vec![],
                    },
                    0..1,
                    load,
                    false,
                )
            })
            .is_err());
        }
    }
}
