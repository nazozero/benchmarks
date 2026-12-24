//! Execute cached, exact RESP2 setup and verification batches outside timing.
use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::Duration;

fn take<'a>(src: &mut &'a [u8], n: usize) -> &'a [u8] {
    let (a, b) = src.split_at(n);
    *src = b;
    a
}
fn number(src: &mut &[u8]) -> usize {
    u32::from_le_bytes(take(src, 4).try_into().unwrap()) as usize
}
fn check(mode: u8, actual: &[u8], expected: &[u8]) -> u64 {
    match mode {
        0 => {
            assert!(actual == expected, "wrong RESP reply");
            0
        }
        1 => {
            let (initial, changed) = expected.split_at(actual.len());
            assert!(
                actual == initial || actual == changed,
                "wrong overwrite value"
            );
            u64::from(actual == changed)
        }
        2 => {
            assert!(actual.starts_with(b"$13\r\n") && actual.ends_with(b"\r\n"));
            let digits = &actual[5..18];
            assert!(digits.iter().all(u8::is_ascii_digit));
            std::str::from_utf8(digits)
                .unwrap()
                .parse::<u64>()
                .unwrap()
                .checked_sub(1_000_000_000_000)
                .unwrap()
        }
        _ => panic!("unknown check"),
    }
}
fn execute(sock: &mut (impl Read + Write), mut src: &[u8]) -> (usize, u64) {
    let mut total = 0;
    let mut count = 0;
    let mut recv = Vec::new();
    while !src.is_empty() {
        let bytes = number(&mut src);
        let replies = number(&mut src);
        let n = number(&mut src);
        assert!((1..=256).contains(&n));
        sock.write_all(take(&mut src, bytes)).unwrap();
        recv.resize(replies, 0);
        sock.read_exact(&mut recv).unwrap();
        let mut input = &recv[..];
        for _ in 0..n {
            let mode = take(&mut src, 1)[0];
            let size = number(&mut src);
            let expected = take(&mut src, if mode == 1 { size * 2 } else { size });
            total += check(mode, take(&mut input, size), expected);
            count += 1;
        }
        assert!(input.is_empty());
    }
    (count, total)
}
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let port: u16 = args[1].parse().unwrap();
    let data = std::fs::read(&args[2]).unwrap();
    let timeout = Duration::from_secs(30);
    let mut sock = TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), timeout).unwrap();
    sock.set_write_timeout(Some(timeout)).unwrap();
    sock.set_read_timeout(Some(timeout)).unwrap();
    sock.set_nodelay(true).unwrap();
    let (count, total) = execute(&mut sock, &data);
    println!("[{count},{total}]");
}
#[test]
fn checks() {
    assert_eq!(check(0, b"+OK\r\n", b"+OK\r\n"), 0);
    assert_eq!(check(1, b"yy", b"xxyy"), 1);
    assert_eq!(check(1, b"xx", b"xxyy"), 0);
    assert_eq!(check(2, b"$13\r\n1000000000012\r\n", b""), 12);
    assert!(std::panic::catch_unwind(|| check(1, b"xy", b"xxyy")).is_err());
}
