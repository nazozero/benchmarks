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
                        assert_eq!(&reply[..7], b"$1024\r\n");
                        assert_eq!(&reply[7..15], &key);
                        assert!(reply[15] == b'0' || (mix && measured && reply[15] == b'1'));
                        assert_eq!(&reply[16..1031], &value[9..]);
                        assert_eq!(&reply[1031..], b"\r\n");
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
