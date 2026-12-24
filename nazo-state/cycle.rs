//! RESP2 closed-loop driver for stateful workloads. No external crates.
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::{Arc, Barrier, OnceLock};
use std::time::{Duration, Instant};

fn hex(s: &str) -> Vec<u8> {
    assert_eq!(s.len() % 2, 0);
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap())
        .collect()
}

// Only flat bulk arrays are unordered. Keep hash field/value pairs intact.
fn groups(data: &[u8], width: usize) -> Vec<&[u8]> {
    let mut result = Vec::new();
    let mut at = 0;
    let number = |start: usize, tag: u8| {
        assert_eq!(data[start], tag);
        let end = start + data[start..].iter().position(|&x| x == b'\r').unwrap();
        assert_eq!(data[end + 1], b'\n');
        (
            std::str::from_utf8(&data[start + 1..end])
                .unwrap()
                .parse::<usize>()
                .unwrap(),
            end + 2,
        )
    };
    let (n, pos) = number(at, b'*');
    at = pos;
    assert_eq!(n % width, 0);
    for _ in 0..n / width {
        let start = at;
        for _ in 0..width {
            let (size, pos) = number(at, b'$');
            at = pos + size + 2;
            assert_eq!(&data[at - 2..at], b"\r\n");
        }
        result.push(&data[start..at]);
    }
    assert_eq!(at, data.len());
    result.sort_unstable();
    result
}

struct Step {
    score: bool,
    mode: usize,
    request: Vec<u8>,
    expected: Vec<u8>,
    reply: Vec<u8>,
}
impl Step {
    fn parse(line: &str) -> Self {
        let mut parts = line.split_whitespace();
        let score = parts.next().unwrap() == "1";
        let mode = parts.next().unwrap().parse().unwrap();
        let request = hex(parts.next().unwrap());
        let expected = hex(parts.next().unwrap());
        let reply = vec![0; expected.len()];
        assert!(parts.next().is_none());
        Self {
            score,
            mode,
            request,
            expected,
            reply,
        }
    }
    fn validate(&self) {
        if self.mode == 0 {
            assert!(self.expected == self.reply, "unexpected RESP2 reply");
        } else {
            assert!(
                groups(&self.expected, self.mode) == groups(&self.reply, self.mode),
                "wrong set/hash"
            );
        }
    }
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    let port: u16 = args[1].parse().unwrap();
    let seconds = Duration::from_secs(args[2].parse().unwrap());
    let clients: usize = args[3].parse().unwrap();
    let script = std::fs::read_to_string(&args[4]).unwrap();
    let mut steps: Vec<_> = script.lines().map(Step::parse).collect();
    assert!(clients > 0 && !steps.is_empty() && steps.len() % clients == 0);
    let per = steps.len() / clients;
    let scored = steps[..per].iter().filter(|s| s.score).count();
    assert!(scored > 0);
    let ready = Arc::new(Barrier::new(clients));
    let start = Arc::new(OnceLock::new());
    let mut workers = Vec::new();
    for _ in 0..clients {
        let mut cycle: Vec<_> = steps.drain(..per).collect();
        let mut sock = TcpStream::connect(("127.0.0.1", port)).unwrap();
        sock.set_nodelay(true).unwrap();
        sock.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        sock.set_write_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let ready = ready.clone();
        let start = start.clone();
        workers.push(std::thread::spawn(move || {
            let mut hist = BTreeMap::<u64, u64>::new();
            let mut cycles = 0u64;
            ready.wait();
            let t = *start.get_or_init(Instant::now);
            while t.elapsed() < seconds {
                for step in &mut cycle {
                    let sent = Instant::now();
                    sock.write_all(&step.request).unwrap();
                    sock.read_exact(&mut step.reply).unwrap();
                    let us = (sent.elapsed().as_nanos() + 999) / 1000;
                    step.validate();
                    if step.score {
                        *hist.entry(us as u64).or_default() += 1;
                    }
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
    println!("{{\"clients\":{},\"cycles\":{},\"count\":{},\"requests\":{},\"elapsed_ns\":{},\"histogram\":{:?}}}",
             clients,cycles,cycles*scored as u64,cycles*per as u64,elapsed.as_nanos(),bins);
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unordered() {
        let a = b"*2\r\n$1\r\na\r\n$1\r\nb\r\n";
        let b = b"*2\r\n$1\r\nb\r\n$1\r\na\r\n";
        assert_eq!(groups(a, 1), groups(b, 1));
        assert_ne!(groups(a, 2), groups(b, 2));
    }
    #[test]
    #[should_panic]
    fn reject_wrong_value() {
        let mut step = Step::parse("1 0 41 3a310d0a");
        step.reply = b":0\r\n".to_vec();
        step.validate();
    }
}
