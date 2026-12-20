//! Minimal benchmark RESP2 client, with one connection per load worker.
//! Bulk data is borrowed from a reused reply buffer. There is no TLS,
//! reconnect, retry or response-allocation policy hidden in the hot path.

use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::Duration;

#[derive(Debug, PartialEq, Eq)]
pub enum Reply<'a> {
    Simple(&'a [u8]),
    Bulk(&'a [u8]),
    Integer(i64),
    Nil,
}

pub struct Client {
    stream: BufReader<TcpStream>,
    request: Vec<u8>,
    line: Vec<u8>,
    value: Vec<u8>,
}

impl Client {
    pub fn connect(address: impl ToSocketAddrs) -> io::Result<Self> {
        let stream = TcpStream::connect(address)?;
        stream.set_nodelay(true)?;
        stream.set_read_timeout(Some(Duration::from_secs(30)))?;
        stream.set_write_timeout(Some(Duration::from_secs(30)))?;
        Ok(Self {
            stream: BufReader::with_capacity(64 * 1024, stream),
            request: Vec::with_capacity(256),
            line: Vec::with_capacity(128),
            value: Vec::with_capacity(256),
        })
    }

    pub fn config_get(&mut self, name: &str) -> io::Result<String> {
        self.request.clear();
        encode(&mut self.request, &[b"CONFIG", b"GET", name.as_bytes()])?;
        self.stream.get_mut().write_all(&self.request)?;
        self.line.clear();
        self.stream.read_until(b'\n', &mut self.line)?;
        if self.line != b"*2\r\n" {
            return Err(io::Error::other("CONFIG GET did not return one pair"));
        }
        match self.read_reply()? {
            Reply::Bulk(k) if k == name.as_bytes() => (),
            _ => return Err(io::Error::other("CONFIG GET key mismatch")),
        }
        match self.read_reply()? {
            Reply::Bulk(v) => Ok(String::from_utf8_lossy(v).into_owned()),
            _ => Err(io::Error::other("CONFIG GET value mismatch")),
        }
    }

    pub fn send_data(
        &mut self,
        data: &crate::config::Data,
        indices: &[usize],
        write: bool,
        version: usize,
        ttl: Option<&[u8]>,
        integer: bool,
    ) -> io::Result<()> {
        self.request.clear();
        for i in indices {
            let key = &data.keys[*i];
            if write {
                let value = if integer {
                    b"0"
                } else {
                    data.value(*i, version)
                };
                if let Some(ttl) = ttl {
                    encode(&mut self.request, &[b"SET", key, value, b"PX", ttl])?;
                } else {
                    encode(&mut self.request, &[b"SET", key, value])?;
                }
            } else {
                encode(&mut self.request, &[b"GET", key])?;
            }
        }
        self.stream.get_mut().write_all(&self.request)
    }

    pub fn execute(&mut self, args: &[&[u8]]) -> io::Result<Reply<'_>> {
        self.request.clear();
        encode(&mut self.request, args)?;
        self.stream.get_mut().write_all(&self.request)?;
        self.read_reply()
    }

    /// One pipeline, with both integer replies checked before counting a transaction.
    pub fn transfer(&mut self, from: &[u8], to: &[u8]) -> io::Result<i64> {
        self.request.clear();
        encode(&mut self.request, &[b"MULTI"])?;
        encode(&mut self.request, &[b"INCRBY", to, b"1"])?;
        encode(&mut self.request, &[b"INCRBY", from, b"-1"])?;
        encode(&mut self.request, &[b"EXEC"])?;
        self.stream.get_mut().write_all(&self.request)?;
        for expected in [b"OK".as_slice(), b"QUEUED", b"QUEUED"] {
            if self.read_reply()? != Reply::Simple(expected) {
                return Err(io::Error::other("transaction queue rejected"));
            }
        }
        self.line.clear();
        self.stream.read_until(b'\n', &mut self.line)?;
        if self.line != b"*2\r\n" {
            return Err(io::Error::other("EXEC did not return a pair"));
        }
        let Reply::Integer(value) = self.read_reply()? else {
            return Err(io::Error::other("missing increment result"));
        };
        if !matches!(self.read_reply()?, Reply::Integer(_)) {
            return Err(io::Error::other("missing decrement result"));
        }
        Ok(value)
    }

    pub fn read_reply(&mut self) -> io::Result<Reply<'_>> {
        self.line.clear();
        self.stream.read_until(b'\n', &mut self.line)?;
        if self.line.len() < 3 || !self.line.ends_with(b"\r\n") {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "invalid RESP header",
            ));
        }
        let body = &self.line[1..self.line.len() - 2];
        match self.line[0] {
            b'+' => Ok(Reply::Simple(body)),
            b':' => Ok(Reply::Integer(parse_integer(body)?)),
            b'-' => Err(io::Error::other(String::from_utf8_lossy(body).into_owned())),
            b'$' => {
                let n = parse_integer(body)?;
                if n == -1 {
                    return Ok(Reply::Nil);
                }
                let n = usize::try_from(n).map_err(|_| {
                    io::Error::new(io::ErrorKind::InvalidData, "negative bulk length")
                })?;
                self.value.resize(n, 0);
                self.stream.read_exact(&mut self.value)?;
                let mut crlf = [0; 2];
                self.stream.read_exact(&mut crlf)?;
                if crlf != *b"\r\n" {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "invalid bulk terminator",
                    ));
                }
                Ok(Reply::Bulk(&self.value))
            }
            _ => Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "unsupported benchmark reply",
            )),
        }
    }
}

fn parse_integer(bytes: &[u8]) -> io::Result<i64> {
    std::str::from_utf8(bytes)
        .ok()
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "invalid RESP integer"))
}

fn encode(out: &mut Vec<u8>, args: &[&[u8]]) -> io::Result<()> {
    write!(out, "*{}\r\n", args.len())?;
    for arg in args {
        write!(out, "${}\r\n", arg.len())?;
        out.extend_from_slice(arg);
        out.extend_from_slice(b"\r\n");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    // The server address is explicit so normal tests cannot modify a
    // developer's running Valkey. The benchmark runner owns the instance.
    #[test]
    #[ignore = "set NAZO_BENCH_VALKEY to a disposable test instance"]
    fn valkey_reference_semantics() {
        let mut client = Client::connect(std::env::var("NAZO_BENCH_VALKEY").unwrap()).unwrap();
        assert_eq!(
            client
                .execute(&[b"SET", b"adapter-test", b"hello"])
                .unwrap(),
            Reply::Simple(b"OK")
        );
        assert_eq!(
            client
                .execute(&[b"SET", b"adapter-test", b"changed", b"NX", b"PX", b"60000"])
                .unwrap(),
            Reply::Nil
        );
        assert_eq!(
            client.execute(&[b"GET", b"adapter-test"]).unwrap(),
            Reply::Bulk(b"hello")
        );
        assert_eq!(
            client.execute(&[b"GETDEL", b"adapter-test"]).unwrap(),
            Reply::Bulk(b"hello")
        );
        assert_eq!(
            client.execute(&[b"GETDEL", b"adapter-test"]).unwrap(),
            Reply::Nil
        );
        assert_eq!(
            client.execute(&[b"SET", b"adapter-test", b"0"]).unwrap(),
            Reply::Simple(b"OK")
        );
        assert_eq!(
            client.execute(&[b"INCRBY", b"adapter-test", b"2"]).unwrap(),
            Reply::Integer(2)
        );
        assert_eq!(
            client.execute(&[b"DEL", b"adapter-test"]).unwrap(),
            Reply::Integer(1)
        );
    }
}
