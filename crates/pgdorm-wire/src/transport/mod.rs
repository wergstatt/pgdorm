//! TCP, TLS (PG SSLRequest + PG 17/18 direct ALPN + mTLS + RFC 5929 channel binding), and Unix sockets.

mod tls;

use std::future::Future;
use std::path::PathBuf;
use std::pin::Pin;
use std::task::{Context, Poll};
use std::time::Duration;

use socket2::{SockRef, TcpKeepalive};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadBuf};
use tokio::net::TcpStream;
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio_rustls::TlsConnector;

use crate::config::{PgConfig, PgHost, SslMode, SslNegotiation};
use crate::error::WireError;

pub(crate) use tls::build_tls_config;
use tls::server_name_for_host;
pub(crate) use tls::tls_server_end_point_digest;

/// Unified async stream over plain TCP, rustls TLS-over-TCP, or Unix domain socket.
pub enum PgStream {
    Tcp(TcpStream),
    Tls(Box<tokio_rustls::client::TlsStream<TcpStream>>),
    #[cfg(unix)]
    Unix(UnixStream),
}

impl PgStream {
    pub const fn is_tls(&self) -> bool {
        matches!(self, PgStream::Tls(_))
    }

    /// 0-RTT non-blocking probe on an idle socket to evict peer-closed or dirty connections
    /// before writing a single byte of the next request.
    pub(crate) fn is_closed_or_dirty(&mut self) -> bool {
        let waker = std::task::Waker::noop();
        let mut cx = Context::from_waker(waker);
        let mut byte = [0u8; 1];
        let mut buf = ReadBuf::new(&mut byte);
        !matches!(Pin::new(self).poll_read(&mut cx, &mut buf), Poll::Pending)
    }

    /// Compute the RFC 5929 §4.1 `tls-server-end-point` channel binding digest of the peer's
    /// leaf X.509 certificate, or `None` if the stream is not TLS.
    pub fn tls_server_end_point_hash(&self) -> Result<Option<Vec<u8>>, WireError> {
        let PgStream::Tls(tls) = self else {
            return Ok(None);
        };
        let certs = tls.get_ref().1.peer_certificates().ok_or_else(|| {
            WireError::Protocol("TLS peer presented no server certificate".into())
        })?;
        let leaf = certs
            .first()
            .ok_or_else(|| WireError::Protocol("TLS peer certificate chain is empty".into()))?;
        Ok(Some(tls_server_end_point_digest(leaf.as_ref())))
    }
}

impl AsyncRead for PgStream {
    fn poll_read(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        match self.get_mut() {
            PgStream::Tcp(s) => Pin::new(s).poll_read(cx, buf),
            PgStream::Tls(s) => Pin::new(s).poll_read(cx, buf),
            #[cfg(unix)]
            PgStream::Unix(s) => Pin::new(s).poll_read(cx, buf),
        }
    }
}

impl AsyncWrite for PgStream {
    fn poll_write(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<std::io::Result<usize>> {
        match self.get_mut() {
            PgStream::Tcp(s) => Pin::new(s).poll_write(cx, buf),
            PgStream::Tls(s) => Pin::new(s).poll_write(cx, buf),
            #[cfg(unix)]
            PgStream::Unix(s) => Pin::new(s).poll_write(cx, buf),
        }
    }

    fn poll_flush(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        match self.get_mut() {
            PgStream::Tcp(s) => Pin::new(s).poll_flush(cx),
            PgStream::Tls(s) => Pin::new(s).poll_flush(cx),
            #[cfg(unix)]
            PgStream::Unix(s) => Pin::new(s).poll_flush(cx),
        }
    }

    fn poll_shutdown(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        match self.get_mut() {
            PgStream::Tcp(s) => Pin::new(s).poll_shutdown(cx),
            PgStream::Tls(s) => Pin::new(s).poll_shutdown(cx),
            #[cfg(unix)]
            PgStream::Unix(s) => Pin::new(s).poll_shutdown(cx),
        }
    }
}

/// Send the 8-byte PostgreSQL `SSLRequest` message (`length=8, code=80877103`) and read 1-byte reply.
async fn negotiate_pg_ssl(tcp: &mut TcpStream) -> Result<bool, WireError> {
    let mut req = bytes::BytesMut::with_capacity(8);
    postgres_protocol::message::frontend::ssl_request(&mut req);
    tcp.write_all(&req).await?;
    tcp.flush().await?;
    let mut reply = [0u8; 1];
    tcp.read_exact(&mut reply).await?;
    match reply[0] {
        b'S' => Ok(true),
        b'N' => Ok(false),
        other => Err(WireError::Protocol(format!(
            "unexpected response to SSLRequest: 0x{other:02x}"
        ))),
    }
}

async fn run_with_timeout<T, F>(timeout: Option<Duration>, fut: F) -> Result<T, WireError>
where
    F: Future<Output = Result<T, WireError>>,
{
    match timeout {
        Some(dur) => tokio::time::timeout(dur, fut)
            .await
            .map_err(|_| WireError::ConnectTimeout(dur))?,
        None => fut.await,
    }
}

fn configure_tcp_keepalive(tcp: &TcpStream, config: &PgConfig) -> Result<(), WireError> {
    let sock = SockRef::from(tcp);
    if !config.keepalives {
        sock.set_keepalive(false)?;
        return Ok(());
    }
    let mut ka = TcpKeepalive::new();
    if let Some(idle) = config.keepalives_idle {
        ka = ka.with_time(idle);
    }
    #[cfg(any(
        target_os = "linux",
        target_os = "macos",
        target_os = "freebsd",
        target_os = "netbsd",
        target_os = "ios",
        target_os = "windows"
    ))]
    if let Some(interval) = config.keepalives_interval {
        ka = ka.with_interval(interval);
    }
    #[cfg(any(
        target_os = "linux",
        target_os = "macos",
        target_os = "freebsd",
        target_os = "netbsd",
        target_os = "ios"
    ))]
    if let Some(count) = config.keepalives_count {
        ka = ka.with_retries(count);
    }
    sock.set_tcp_keepalive(&ka)?;
    #[cfg(any(target_os = "linux", target_os = "android"))]
    if let Some(timeout) = config.tcp_user_timeout {
        sock.set_tcp_user_timeout(Some(timeout))?;
    }
    Ok(())
}

#[cfg(unix)]
async fn connect_unix_socket(dir: &str, port: u16) -> Result<UnixStream, WireError> {
    if dir.starts_with('@') {
        #[cfg(any(target_os = "linux", target_os = "android"))]
        {
            use std::os::linux::net::SocketAddrExt;

            let full = crate::config::format_unix_socket_addr(dir, port);
            let name = full.strip_prefix('@').unwrap_or(&full).as_bytes().to_vec();
            let std_stream = tokio::task::spawn_blocking(
                move || -> std::io::Result<std::os::unix::net::UnixStream> {
                    let addr = std::os::unix::net::SocketAddr::from_abstract_name(&name)?;
                    let stream = std::os::unix::net::UnixStream::connect_addr(&addr)?;
                    stream.set_nonblocking(true)?;
                    Ok(stream)
                },
            )
            .await
            .map_err(|e| {
                WireError::Protocol(format!("abstract Unix socket connect task failed: {e}"))
            })??;
            return Ok(UnixStream::from_std(std_stream)?);
        }
        #[cfg(not(any(target_os = "linux", target_os = "android")))]
        {
            let _ = port;
            return Err(WireError::Protocol(
                "abstract Unix domain sockets (@...) are only supported on Linux".into(),
            ));
        }
    }
    let sock_path = PathBuf::from(dir).join(format!(".s.PGSQL.{port}"));
    UnixStream::connect(&sock_path).await.map_err(|e| {
        WireError::Io(std::io::Error::new(
            e.kind(),
            format!("{}: {e}", sock_path.display()),
        ))
    })
}

async fn finish_tls_handshake(
    tcp: TcpStream,
    host: &str,
    config: &PgConfig,
    label: &str,
) -> Result<PgStream, WireError> {
    let tls_cfg = build_tls_config(config)?;
    let connector = TlsConnector::from(tls_cfg);
    let sni = server_name_for_host(host)?;
    let tls = connector
        .connect(sni, tcp)
        .await
        .map_err(|e| WireError::Protocol(format!("{label}: {e}")))?;
    Ok(PgStream::Tls(Box::new(tls)))
}

/// Open a transport stream to `host` obeying `sslmode`, `sslrootcert`, `sslcert`/`sslkey`,
/// `sslnegotiation`, TCP keepalives, and `connect_timeout`.
pub async fn connect_stream(
    host: &PgHost,
    config: &PgConfig,
    force_tls: bool,
) -> Result<PgStream, WireError> {
    run_with_timeout(config.connect_timeout, async move {
        match host {
            PgHost::Unix { dir, port } => {
                #[cfg(unix)]
                {
                    if matches!(
                        config.sslmode,
                        SslMode::Require | SslMode::VerifyCa | SslMode::VerifyFull
                    ) {
                        return Err(WireError::InvalidDsn(
                            "TLS sslmode is not supported over Unix domain sockets".into(),
                        ));
                    }
                    let stream = connect_unix_socket(dir, *port).await?;
                    Ok(PgStream::Unix(stream))
                }
                #[cfg(not(unix))]
                {
                    let _ = (dir, port);
                    Err(WireError::Protocol(
                        "Unix domain sockets are not supported on this platform".into(),
                    ))
                }
            }
            PgHost::Tcp { host: h, port } => {
                let addr = format!("{h}:{port}");
                let mut tcp = TcpStream::connect(&addr).await.map_err(|e| {
                    WireError::Io(std::io::Error::new(e.kind(), format!("{addr}: {e}")))
                })?;
                tcp.set_nodelay(true)?;
                configure_tcp_keepalive(&tcp, config)?;

                let want_tls = force_tls
                    || matches!(
                        config.sslmode,
                        SslMode::Prefer
                            | SslMode::Require
                            | SslMode::VerifyCa
                            | SslMode::VerifyFull
                    );
                let require_tls = force_tls
                    || matches!(
                        config.sslmode,
                        SslMode::Require | SslMode::VerifyCa | SslMode::VerifyFull
                    );

                if !want_tls {
                    return Ok(PgStream::Tcp(tcp));
                }

                if config.sslnegotiation == SslNegotiation::Direct {
                    return finish_tls_handshake(tcp, h, config, "direct TLS handshake failed")
                        .await;
                }

                let accepted = negotiate_pg_ssl(&mut tcp).await?;
                if !accepted {
                    if require_tls {
                        return Err(WireError::Protocol(
                            "PostgreSQL server rejected SSLRequest but sslmode requires TLS".into(),
                        ));
                    }
                    return Ok(PgStream::Tcp(tcp));
                }

                finish_tls_handshake(tcp, h, config, "TLS handshake failed").await
            }
        }
    })
    .await
}

/// Send an out-of-band PostgreSQL `CancelRequest` over TCP or Unix socket.
pub async fn send_cancel_request_to_host(host: &PgHost, pid: i32, secret_key: i32) {
    let mut buf = bytes::BytesMut::with_capacity(16);
    postgres_protocol::message::frontend::cancel_request(pid, secret_key, &mut buf);
    match host {
        PgHost::Tcp { host: h, port } => {
            if let Ok(mut tcp) = TcpStream::connect(format!("{h}:{port}")).await {
                let _ = tcp.set_nodelay(true);
                let _ = tcp.write_all(&buf).await;
                let _ = tcp.flush().await;
            }
        }
        PgHost::Unix { dir, port } => {
            #[cfg(unix)]
            {
                if let Ok(mut sock) = connect_unix_socket(dir, *port).await {
                    let _ = sock.write_all(&buf).await;
                    let _ = sock.flush().await;
                }
            }
            #[cfg(not(unix))]
            {
                let _ = (dir, port);
            }
        }
    }
}
