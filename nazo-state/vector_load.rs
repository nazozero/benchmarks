//! Ordered, bounded RESP2 vector ingestion. Each fresh key must return integer 1.
use std::io::{self, BufReader, Read, Write};
use std::net::TcpStream;
use std::time::Duration;

const DEPTH: usize = 64;
const SAMPLE: usize = 4096;

fn bulk(out: &mut Vec<u8>, value: &[u8]) {
    write!(out, "${}\r\n", value.len()).unwrap();
    out.extend_from_slice(value);
    out.extend_from_slice(b"\r\n");
}

fn command(out: &mut Vec<u8>, api: &str, name: &[u8], key: &[u8], data: &[u8]) {
    match api {
        "ft" | "idx" => {
            out.extend_from_slice(b"*4\r\n$4\r\nHSET\r\n");
            bulk(out, key);
            bulk(out, b"v");
            bulk(out, data);
        }
        "vsim" | "xvsim" => {
            out.extend_from_slice(if api == "vsim" { b"*6\r\n" } else { b"*8\r\n" });
            bulk(out, b"VADD");
            bulk(out, name);
            bulk(out, b"FP32");
            bulk(out, data);
            bulk(out, key);
            bulk(out, b"NOQUANT");
            if api == "xvsim" {
                bulk(out, b"XDISTANCE_METRIC");
                bulk(out, b"COSINE");
            }
        }
        _ => panic!("unknown vector interface"),
    }
}

fn load(
    mut socket: impl Read + Write,
    mut input: impl Read,
    mut progress: impl Write,
    api: &str,
    name: &[u8],
    count: usize,
    width: usize,
) -> io::Result<()> {
    assert!(count > 0 && width > 0);
    let mut row = vec![0; width];
    let mut key = name.to_vec();
    let mut batch = Vec::new();
    let mut replies = [0; DEPTH * 4];
    for first in (0..count).step_by(DEPTH) {
        let n = DEPTH.min(count - first);
        batch.clear();
        for i in first..first + n {
            input.read_exact(&mut row)?;
            key.truncate(name.len());
            write!(key, ":{i}")?;
            command(&mut batch, api, name, &key, &row);
        }
        socket.write_all(&batch)?;
        socket.read_exact(&mut replies[..4 * n])?;
        for (offset, reply) in replies[..4 * n].chunks_exact(4).enumerate() {
            if reply != b":1\r\n" {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("wrong insertion reply at row {}", first + offset),
                ));
            }
        }
        if (first + n) % SAMPLE == 0 || first + n == count {
            writeln!(progress, "{}", first + n)?;
            progress.flush()?;
        }
    }
    // A shifted or surplus reply must not survive the last batch.
    socket.write_all(b"*1\r\n$4\r\nPING\r\n")?;
    let mut pong = [0; 7];
    socket.read_exact(&mut pong)?;
    if &pong != b"+PONG\r\n" || input.read(&mut [0])? != 0 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "unexpected vector stream tail",
        ));
    }
    Ok(())
}

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let port: u16 = args[1].parse().unwrap();
    let timeout = Duration::from_secs(60);
    let sock = TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), timeout)?;
    sock.set_nodelay(true)?;
    sock.set_write_timeout(Some(timeout))?;
    sock.set_read_timeout(Some(timeout))?;
    load(
        sock,
        BufReader::new(io::stdin().lock()),
        io::stdout().lock(),
        &args[2],
        args[3].as_bytes(),
        args[4].parse().unwrap(),
        args[5].parse().unwrap(),
    )
}
