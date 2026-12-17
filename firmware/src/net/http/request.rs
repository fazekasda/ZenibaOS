// SPDX-License-Identifier: Apache-2.0
//! HTTP/1.1 request serialization for the general HTTP and HTTPS client.
//! Plan row N62.
//!
//! The contract is the HTTP client item in `docs/network-design.md`: methods
//! GET, HEAD, POST, PUT, PATCH and DELETE, a body of bytes or a declared-length
//! upload, Host, framing and connection headers generated here, names, lengths
//! and control characters validated. V1 has no general client; its GET stays
//! in [`super::legacy`] and is not built from this module.
//!
//! The module writes the request head into a caller buffer and counts upload
//! bytes. It holds no socket and no body. Caller duties:
//!
//! - Send the head, then exactly the body length the head declares. For an
//!   upload, pass every write to [`Upload::accept`] before sending it and call
//!   [`Upload::finish`] before reading the response.
//! - Look up, connect and verify TLS against the host this module validated.
//!
//! Rules:
//!
//! - Host is written in lower case. It carries the port when the port is not
//!   the scheme's default, 80 for HTTP and 443 for HTTPS (RFC 9110 7.2).
//! - The caller cannot name Host, Content-Length, Transfer-Encoding,
//!   Connection, Keep-Alive, Proxy-Connection, TE, Trailer, Upgrade or Expect.
//!   This module generates the first four or refuses them; a second framing
//!   or connection header would conflict with the generated one.
//! - POST, PUT and PATCH always carry Content-Length, also 0. DELETE carries
//!   it only with a body. GET and HEAD refuse a body.
//! - The request ends with `Connection: close`: one request per connection.
//! - Nothing is chunked. A body of unknown length is refused by the type: an
//!   upload declares its length first.

/// Longest host name, as in DNS.
pub const MAX_HOST: usize = 253;
/// Longest request target in bytes.
pub const MAX_TARGET: usize = 256;
/// Most caller header lines.
pub const MAX_HEADERS: usize = 16;
/// Longest caller header name in bytes.
pub const MAX_NAME: usize = 64;
/// Longest caller header value in bytes.
pub const MAX_VALUE: usize = 256;
/// Largest request head in bytes. Callers may pass a smaller buffer.
pub const MAX_HEAD: usize = 2048;

/// Header names the caller may not send, in lower case.
const RESERVED: [&str; 10] = [
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-connection",
    "te",
    "trailer",
    "upgrade",
    "expect",
];

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Scheme {
    Http,
    Https,
}

impl Scheme {
    /// Port when the URL names none.
    pub const fn default_port(self) -> u16 {
        match self {
            Self::Http => 80,
            Self::Https => 443,
        }
    }
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Method {
    Get,
    Head,
    Post,
    Put,
    Patch,
    Delete,
}

impl Method {
    pub const fn name(self) -> &'static str {
        match self {
            Self::Get => "GET",
            Self::Head => "HEAD",
            Self::Post => "POST",
            Self::Put => "PUT",
            Self::Patch => "PATCH",
            Self::Delete => "DELETE",
        }
    }

    /// Whether the method may carry a body.
    pub const fn allows_body(self) -> bool {
        !matches!(self, Self::Get | Self::Head)
    }

    /// Whether Content-Length is sent also when there is no body.
    const fn expects_body(self) -> bool {
        matches!(self, Self::Post | Self::Put | Self::Patch)
    }
}

/// The request body as the head declares it.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Body<'a> {
    None,
    /// The whole body, sent after the head.
    Bytes(&'a [u8]),
    /// An upload of exactly this many bytes, counted by [`Upload`].
    Declared(u32),
}

impl Body<'_> {
    /// The declared length, `None` when there is no body. A body of bytes
    /// longer than `u32::MAX` is refused before this is used.
    fn length(&self) -> Option<u64> {
        match *self {
            Self::None => None,
            Self::Bytes(bytes) => Some(bytes.len() as u64),
            Self::Declared(length) => Some(u64::from(length)),
        }
    }
}

/// Why a request was refused. The checks run in field order: scheme and port,
/// host, method and body, target, headers, then the size of the head.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum RequestError {
    /// Port 0.
    Port,
    /// Empty, longer than `MAX_HOST`, or a byte other than a letter, digit,
    /// dot or hyphen. IPv6 literals are not supported.
    Host,
    /// Not "/" followed by visible ASCII, or longer than `MAX_TARGET`.
    Target,
    /// GET or HEAD with a body, or a body longer than `u32::MAX`.
    BodyNotAllowed,
    /// More than `MAX_HEADERS` caller headers.
    TooManyHeaders,
    /// A name that is empty, longer than `MAX_NAME` or not a token.
    HeaderName,
    /// A name this module generates or refuses, see the module comment.
    ReservedHeader,
    /// A value longer than `MAX_VALUE`, with CR, LF or another control
    /// character, non-ASCII, or white space at either end.
    HeaderValue,
    /// The head does not fit the buffer or `MAX_HEAD`.
    TooLong,
}

/// Why an upload broke its declared length.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum UploadError {
    /// A write would pass the declared length. Nothing of it was counted.
    TooLong,
    /// Finished before the declared length.
    TooShort,
}

/// One request head to write.
#[derive(Copy, Clone, Debug)]
pub struct Request<'a> {
    pub method: Method,
    pub scheme: Scheme,
    /// As written. It is sent in lower case.
    pub host: &'a str,
    pub port: u16,
    /// Path and query in origin form. A fragment must be removed first.
    pub target: &'a str,
    /// Name and value of each caller header, in sending order.
    pub headers: &'a [(&'a str, &'a str)],
    pub body: Body<'a>,
}

impl Request<'_> {
    /// Check every field without writing.
    pub fn check(&self) -> Result<(), RequestError> {
        if self.port == 0 {
            return Err(RequestError::Port);
        }
        check_host(self.host)?;
        match self.body {
            Body::Bytes(bytes) if u32::try_from(bytes.len()).is_err() => {
                return Err(RequestError::BodyNotAllowed);
            }
            Body::None => {}
            _ if !self.method.allows_body() => return Err(RequestError::BodyNotAllowed),
            _ => {}
        }
        check_target(self.target)?;
        if self.headers.len() > MAX_HEADERS {
            return Err(RequestError::TooManyHeaders);
        }
        for (name, value) in self.headers {
            check_name(name)?;
            check_value(value)?;
        }
        Ok(())
    }

    /// Check the request and write its head, blank line included, to the
    /// start of `out`. Returns its length. On an error `out` may hold part of
    /// a head and must not be sent.
    pub fn write_head(&self, out: &mut [u8]) -> Result<usize, RequestError> {
        self.check()?;
        let limit = out.len().min(MAX_HEAD);
        let mut w = Writer {
            out: &mut out[..limit],
            length: 0,
        };
        w.put(self.method.name().as_bytes())?;
        w.put(b" ")?;
        w.put(self.target.as_bytes())?;
        w.put(b" HTTP/1.1\r\nHost: ")?;
        for b in self.host.bytes() {
            w.put(&[b.to_ascii_lowercase()])?;
        }
        if self.port != self.scheme.default_port() {
            w.put(b":")?;
            w.number(u64::from(self.port))?;
        }
        w.put(b"\r\n")?;
        for (name, value) in self.headers {
            w.put(name.as_bytes())?;
            w.put(b": ")?;
            w.put(value.as_bytes())?;
            w.put(b"\r\n")?;
        }
        let length = match self.body.length() {
            Some(length) => Some(length),
            None if self.method.expects_body() => Some(0),
            None => None,
        };
        if let Some(length) = length {
            w.put(b"Content-Length: ")?;
            w.number(length)?;
            w.put(b"\r\n")?;
        }
        w.put(b"Connection: close\r\n\r\n")?;
        Ok(w.length)
    }
}

fn check_host(host: &str) -> Result<(), RequestError> {
    let byte = |b: u8| b.is_ascii_alphanumeric() || b == b'.' || b == b'-';
    if host.is_empty() || host.len() > MAX_HOST || !host.bytes().all(byte) {
        return Err(RequestError::Host);
    }
    Ok(())
}

fn check_target(target: &str) -> Result<(), RequestError> {
    if target.len() > MAX_TARGET
        || !target.starts_with('/')
        || !target.bytes().all(|b| b.is_ascii_graphic())
    {
        return Err(RequestError::Target);
    }
    Ok(())
}

/// A token character, RFC 9110 5.6.2.
fn is_tchar(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b)
}

fn check_name(name: &str) -> Result<(), RequestError> {
    if name.is_empty() || name.len() > MAX_NAME || !name.bytes().all(is_tchar) {
        return Err(RequestError::HeaderName);
    }
    if RESERVED.iter().any(|r| name.eq_ignore_ascii_case(r)) {
        return Err(RequestError::ReservedHeader);
    }
    Ok(())
}

/// Visible ASCII with single spaces or tabs inside. An empty value is allowed.
fn check_value(value: &str) -> Result<(), RequestError> {
    let bytes = value.as_bytes();
    let inner = |b: &u8| b.is_ascii_graphic() || *b == b' ' || *b == b'\t';
    let blank = |b: Option<&u8>| matches!(b, Some(b' ' | b'\t'));
    if bytes.len() > MAX_VALUE
        || !bytes.iter().all(inner)
        || blank(bytes.first())
        || blank(bytes.last())
    {
        return Err(RequestError::HeaderValue);
    }
    Ok(())
}

struct Writer<'o> {
    out: &'o mut [u8],
    length: usize,
}

impl Writer<'_> {
    fn put(&mut self, bytes: &[u8]) -> Result<(), RequestError> {
        let end = self.length + bytes.len();
        let room = self
            .out
            .get_mut(self.length..end)
            .ok_or(RequestError::TooLong)?;
        room.copy_from_slice(bytes);
        self.length = end;
        Ok(())
    }

    fn number(&mut self, mut value: u64) -> Result<(), RequestError> {
        let mut digits = [0u8; 20];
        let mut start = digits.len();
        loop {
            start -= 1;
            digits[start] = b'0' + (value % 10) as u8;
            value /= 10;
            if value == 0 {
                break;
            }
        }
        self.put(&digits[start..])
    }
}

/// Counts the bytes of a declared-length upload.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Upload {
    declared: u32,
    sent: u32,
}

impl Upload {
    pub const fn new(declared: u32) -> Self {
        Self { declared, sent: 0 }
    }

    /// Count a write of `length` bytes, or refuse it whole if it would pass
    /// the declared length.
    pub fn accept(&mut self, length: usize) -> Result<(), UploadError> {
        let left = self.remaining() as usize;
        if length > left {
            return Err(UploadError::TooLong);
        }
        // `length` is at most `remaining`, which is a `u32`.
        self.sent += length as u32;
        Ok(())
    }

    /// Bytes still owed.
    pub const fn remaining(&self) -> u32 {
        self.declared - self.sent
    }

    /// Succeed only when exactly the declared length was counted.
    pub const fn finish(&self) -> Result<(), UploadError> {
        if self.sent == self.declared {
            Ok(())
        } else {
            Err(UploadError::TooShort)
        }
    }
}

#[cfg(test)]
mod tests {
    //! V1 has no general client. The GET tests compare with
    //! [`super::super::legacy`], whose request differs on purpose: it adds
    //! User-Agent and Accept-Encoding and never puts the port in Host.

    use super::*;
    use std::{format, string::String, vec::Vec};

    fn base<'a>() -> Request<'a> {
        Request {
            method: Method::Get,
            scheme: Scheme::Https,
            host: "example.com",
            port: 443,
            target: "/",
            headers: &[],
            body: Body::None,
        }
    }

    fn head(request: &Request) -> Result<String, RequestError> {
        let mut out = [0; MAX_HEAD];
        let length = request.write_head(&mut out)?;
        Ok(String::from_utf8(out[..length].to_vec()).unwrap())
    }

    #[test]
    fn plain_get() {
        assert_eq!(
            head(&base()).unwrap(),
            "GET / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n"
        );
    }

    #[test]
    fn get_matches_legacy_request_line_and_host() {
        let url = super::super::legacy::Url::parse("https://Example.COM/a?b=c").unwrap();
        let mut legacy = [0; super::super::legacy::MAX_REQUEST];
        let n = url.write_request(&mut legacy);
        let legacy = core::str::from_utf8(&legacy[..n]).unwrap();
        let ours = head(&Request {
            host: "Example.COM",
            target: url.path(),
            ..base()
        })
        .unwrap();
        let prefix = "GET /a?b=c HTTP/1.1\r\nHost: example.com\r\n";
        assert!(legacy.starts_with(prefix));
        assert!(ours.starts_with(prefix));
    }

    #[test]
    fn every_method_name_and_length_rule() {
        let cases = [
            (Method::Get, "GET", false),
            (Method::Head, "HEAD", false),
            (Method::Post, "POST", true),
            (Method::Put, "PUT", true),
            (Method::Patch, "PATCH", true),
            (Method::Delete, "DELETE", false),
        ];
        for (method, name, zero) in cases {
            let text = head(&Request { method, ..base() }).unwrap();
            assert!(
                text.starts_with(&format!("{name} / HTTP/1.1\r\n")),
                "{text}"
            );
            assert_eq!(text.contains("Content-Length: 0\r\n"), zero, "{name}");
        }
    }

    #[test]
    fn host_port_only_when_not_default() {
        let cases = [
            (Scheme::Https, 443, "example.com"),
            (Scheme::Https, 80, "example.com:80"),
            (Scheme::Https, 8443, "example.com:8443"),
            (Scheme::Http, 80, "example.com"),
            (Scheme::Http, 443, "example.com:443"),
            (Scheme::Http, 1, "example.com:1"),
            (Scheme::Http, 65535, "example.com:65535"),
        ];
        for (scheme, port, host) in cases {
            let text = head(&Request {
                scheme,
                port,
                ..base()
            })
            .unwrap();
            assert!(text.contains(&format!("\r\nHost: {host}\r\n")), "{text}");
        }
        assert_eq!(
            head(&Request { port: 0, ..base() }),
            Err(RequestError::Port)
        );
    }

    #[test]
    fn host_rules() {
        let long = "a".repeat(MAX_HOST);
        assert!(
            head(&Request {
                host: &long,
                ..base()
            })
            .is_ok()
        );
        let longer = "a".repeat(MAX_HOST + 1);
        assert_eq!(
            head(&Request {
                host: &longer,
                ..base()
            }),
            Err(RequestError::Host)
        );
        for host in [
            "",
            "a b",
            "a\r\nX: y",
            "[::1]",
            "a:80",
            "a/b",
            "é.com",
            "a_b",
        ] {
            assert_eq!(
                head(&Request { host, ..base() }),
                Err(RequestError::Host),
                "{host:?}"
            );
        }
        assert!(
            head(&Request {
                host: "MiXeD.Example",
                ..base()
            })
            .unwrap()
            .contains("Host: mixed.example\r\n")
        );
    }

    #[test]
    fn target_rules() {
        let long = format!("/{}", "a".repeat(MAX_TARGET - 1));
        assert!(
            head(&Request {
                target: &long,
                ..base()
            })
            .is_ok()
        );
        let longer = format!("/{}", "a".repeat(MAX_TARGET));
        assert_eq!(
            head(&Request {
                target: &longer,
                ..base()
            }),
            Err(RequestError::Target)
        );
        for target in [
            "",
            "a",
            "*",
            "http://x/",
            "/a b",
            "/a\r\n",
            "/a\n",
            "/\x7f",
            "/é",
        ] {
            assert_eq!(
                head(&Request { target, ..base() }),
                Err(RequestError::Target),
                "{target:?}"
            );
        }
    }

    #[test]
    fn every_byte_in_a_target_value_and_name() {
        for b in 0u8..=255 {
            let Ok(c) = core::str::from_utf8(&[b]).map(String::from) else {
                continue;
            };
            let target = format!("/{c}");
            let ok = b.is_ascii_graphic();
            assert_eq!(
                head(&Request {
                    target: &target,
                    ..base()
                })
                .is_ok(),
                ok,
                "{b}"
            );

            let value = format!("a{c}a");
            let ok = b.is_ascii_graphic() || b == b' ' || b == b'\t';
            let headers = [("X", value.as_str())];
            assert_eq!(
                head(&Request {
                    headers: &headers,
                    ..base()
                })
                .is_ok(),
                ok,
                "{b}"
            );

            let name = format!("X{c}");
            let headers = [(name.as_str(), "v")];
            assert_eq!(
                head(&Request {
                    headers: &headers,
                    ..base()
                })
                .is_ok(),
                is_tchar(b),
                "{b}"
            );
        }
    }

    #[test]
    fn crlf_injection_refused_everywhere() {
        let headers = [("X", "a\r\nHost: evil")];
        assert_eq!(
            head(&Request {
                headers: &headers,
                ..base()
            }),
            Err(RequestError::HeaderValue)
        );
        let headers = [("X\r\nHost", "evil")];
        assert_eq!(
            head(&Request {
                headers: &headers,
                ..base()
            }),
            Err(RequestError::HeaderName)
        );
        let headers = [("X", "a\n b")];
        assert_eq!(
            head(&Request {
                headers: &headers,
                ..base()
            }),
            Err(RequestError::HeaderValue)
        );
        let headers = [("X", "a\rb")];
        assert_eq!(
            head(&Request {
                headers: &headers,
                ..base()
            }),
            Err(RequestError::HeaderValue)
        );
        assert_eq!(
            head(&Request {
                target: "/\r\nHost: evil",
                ..base()
            }),
            Err(RequestError::Target)
        );
        assert_eq!(
            head(&Request {
                host: "a\r\nb",
                ..base()
            }),
            Err(RequestError::Host)
        );
    }

    #[test]
    fn value_edges() {
        for value in ["", "a", "a b", "a\tb", "x".repeat(MAX_VALUE).as_str()] {
            let headers = [("X", value)];
            assert!(
                head(&Request {
                    headers: &headers,
                    ..base()
                })
                .is_ok(),
                "{value:?}"
            );
        }
        for value in [
            " a",
            "a ",
            "\ta",
            "a\t",
            " ",
            "x".repeat(MAX_VALUE + 1).as_str(),
        ] {
            let headers = [("X", value)];
            assert_eq!(
                head(&Request {
                    headers: &headers,
                    ..base()
                }),
                Err(RequestError::HeaderValue),
                "{value:?}"
            );
        }
        let name = "x".repeat(MAX_NAME);
        let headers = [(name.as_str(), "v")];
        assert!(
            head(&Request {
                headers: &headers,
                ..base()
            })
            .is_ok()
        );
        let name = "x".repeat(MAX_NAME + 1);
        let headers = [(name.as_str(), "v")];
        assert_eq!(
            head(&Request {
                headers: &headers,
                ..base()
            }),
            Err(RequestError::HeaderName)
        );
        let headers = [("", "v")];
        assert_eq!(
            head(&Request {
                headers: &headers,
                ..base()
            }),
            Err(RequestError::HeaderName)
        );
    }

    #[test]
    fn reserved_names_refused_in_any_case() {
        // Written out, not taken from `RESERVED`, so a typo there fails.
        let names = [
            "host",
            "content-length",
            "transfer-encoding",
            "connection",
            "keep-alive",
            "proxy-connection",
            "te",
            "trailer",
            "upgrade",
            "expect",
        ];
        for name in names {
            for spelled in [String::from(name), name.to_ascii_uppercase(), {
                let mut s = String::from(name);
                s[..1].make_ascii_uppercase();
                s
            }] {
                let headers = [(spelled.as_str(), "1")];
                assert_eq!(
                    head(&Request {
                        method: Method::Post,
                        headers: &headers,
                        ..base()
                    }),
                    Err(RequestError::ReservedHeader),
                    "{spelled}"
                );
            }
        }
        // Near misses are ordinary names.
        for name in ["Hosts", "Content-Lengths", "TE2", "X-Host", "Content-Type"] {
            let headers = [(name, "1")];
            assert!(
                head(&Request {
                    headers: &headers,
                    ..base()
                })
                .is_ok(),
                "{name}"
            );
        }
    }

    #[test]
    fn header_count_and_order() {
        let many: Vec<(&str, &str)> = (0..MAX_HEADERS).map(|_| ("A", "b")).collect();
        let text = head(&Request {
            headers: &many,
            ..base()
        })
        .unwrap();
        assert_eq!(text.matches("\r\nA: b").count(), MAX_HEADERS);
        let more: Vec<(&str, &str)> = (0..=MAX_HEADERS).map(|_| ("A", "b")).collect();
        assert_eq!(
            head(&Request {
                headers: &more,
                ..base()
            }),
            Err(RequestError::TooManyHeaders)
        );

        let headers = [("B", "1"), ("A", "2"), ("B", "3")];
        assert_eq!(
            head(&Request {
                method: Method::Post,
                headers: &headers,
                ..base()
            })
            .unwrap(),
            "POST / HTTP/1.1\r\nHost: example.com\r\nB: 1\r\nA: 2\r\nB: 3\r\n\
             Content-Length: 0\r\nConnection: close\r\n\r\n"
        );
    }

    #[test]
    fn bodies() {
        let text = head(&Request {
            method: Method::Put,
            body: Body::Bytes(b"hello"),
            ..base()
        });
        assert!(
            text.unwrap()
                .contains("\r\nContent-Length: 5\r\nConnection: close\r\n\r\n")
        );
        let text = head(&Request {
            method: Method::Delete,
            body: Body::Bytes(b""),
            ..base()
        });
        assert!(text.unwrap().contains("\r\nContent-Length: 0\r\n"));
        let text = head(&Request {
            method: Method::Patch,
            body: Body::Declared(u32::MAX),
            ..base()
        });
        assert!(text.unwrap().contains("\r\nContent-Length: 4294967295\r\n"));
        for method in [Method::Get, Method::Head] {
            for body in [Body::Bytes(b""), Body::Bytes(b"x"), Body::Declared(0)] {
                assert_eq!(
                    head(&Request {
                        method,
                        body,
                        ..base()
                    }),
                    Err(RequestError::BodyNotAllowed)
                );
            }
        }
    }

    #[test]
    fn buffer_edges() {
        let request = Request {
            method: Method::Post,
            body: Body::Declared(7),
            ..base()
        };
        let full = head(&request).unwrap();
        let mut out = [0u8; MAX_HEAD];
        assert_eq!(request.write_head(&mut out[..full.len()]), Ok(full.len()));
        assert_eq!(
            request.write_head(&mut out[..full.len() - 1]),
            Err(RequestError::TooLong)
        );
        assert_eq!(request.write_head(&mut []), Err(RequestError::TooLong));
    }

    #[test]
    fn largest_request_fits_max_head() {
        let host = "h".repeat(MAX_HOST);
        let target = format!("/{}", "t".repeat(MAX_TARGET - 1));
        let name = "n".repeat(MAX_NAME);
        let value = "v".repeat(MAX_VALUE);
        let headers: Vec<(&str, &str)> = (0..MAX_HEADERS)
            .map(|_| (name.as_str(), value.as_str()))
            .collect();
        let request = Request {
            method: Method::Delete,
            host: &host,
            target: &target,
            headers: &headers,
            port: 65535,
            body: Body::Declared(u32::MAX),
            ..base()
        };
        // Sixteen full headers alone are 5,248 bytes: MAX_HEAD binds.
        let mut out = [0u8; 8192];
        assert_eq!(request.write_head(&mut out), Err(RequestError::TooLong));
        let few = &headers[..3];
        let text = head(&Request {
            headers: few,
            ..request
        })
        .unwrap();
        assert!(text.len() <= MAX_HEAD);
        assert!(text.ends_with("\r\nContent-Length: 4294967295\r\nConnection: close\r\n\r\n"));
    }

    #[test]
    fn check_order() {
        let headers = [("Host", "x")];
        let bad = Request {
            port: 0,
            host: "",
            target: "",
            method: Method::Get,
            body: Body::Bytes(b"x"),
            headers: &headers,
            ..base()
        };
        assert_eq!(bad.check(), Err(RequestError::Port));
        assert_eq!(Request { port: 1, ..bad }.check(), Err(RequestError::Host));
        assert_eq!(
            Request {
                port: 1,
                host: "a",
                ..bad
            }
            .check(),
            Err(RequestError::BodyNotAllowed)
        );
        let bad = Request {
            port: 1,
            host: "a",
            body: Body::None,
            ..bad
        };
        assert_eq!(bad.check(), Err(RequestError::Target));
        assert_eq!(
            Request { target: "/", ..bad }.check(),
            Err(RequestError::ReservedHeader)
        );
    }

    #[test]
    fn upload_counts_exactly() {
        let mut up = Upload::new(10);
        assert_eq!(up.finish(), Err(UploadError::TooShort));
        assert_eq!(up.accept(0), Ok(()));
        assert_eq!(up.accept(4), Ok(()));
        assert_eq!(up.remaining(), 6);
        assert_eq!(up.accept(7), Err(UploadError::TooLong));
        assert_eq!(up.remaining(), 6, "a refused write counts nothing");
        assert_eq!(up.finish(), Err(UploadError::TooShort));
        assert_eq!(up.accept(6), Ok(()));
        assert_eq!(up.finish(), Ok(()));
        assert_eq!(up.accept(1), Err(UploadError::TooLong));
        assert_eq!(up.accept(0), Ok(()));

        assert_eq!(Upload::new(0).finish(), Ok(()));
        let mut big = Upload::new(u32::MAX);
        assert_eq!(big.accept(usize::MAX), Err(UploadError::TooLong));
        assert_eq!(big.accept(u32::MAX as usize), Ok(()));
        assert_eq!(big.finish(), Ok(()));
    }
}
