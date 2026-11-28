//! TCP, TLS (PG SSLRequest + PG 17/18 direct ALPN), and Unix domain socket transports.

use std::fs::File;
use std::io::BufReader;
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};

use rustls_pki_types::{CertificateDer, ServerName, UnixTime};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadBuf};
use tokio::net::TcpStream;
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio_rustls::rustls::client::danger::{
    HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier,
};
use tokio_rustls::rustls::{ClientConfig, DigitallySignedStruct, RootCertStore, SignatureScheme};
use tokio_rustls::TlsConnector;

use crate::config::{PgConfig, PgHost, SslMode, SslNegotiation};
use crate::error::WireError;

/// Unified async stream over plain TCP, rustls TLS-over-TCP, or Unix domain socket.
pub enum PgStream {
    Tcp(TcpStream),
    Tls(Box<tokio_rustls::client::TlsStream<TcpStream>>),
    #[cfg(unix)]
    Unix(UnixStream),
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

/// Certificate verifier used for `sslmode=prefer|require` (encrypted channel, no CA verification).
#[derive(Debug)]
struct NoCertVerifier {
    algs: tokio_rustls::rustls::crypto::WebPkiSupportedAlgorithms,
}

impl ServerCertVerifier for NoCertVerifier {
    fn verify_server_cert(
        &self,
        _end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, tokio_rustls::rustls::Error> {
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, tokio_rustls::rustls::Error> {
        tokio_rustls::rustls::crypto::verify_tls12_signature(message, cert, dss, &self.algs)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, tokio_rustls::rustls::Error> {
        tokio_rustls::rustls::crypto::verify_tls13_signature(message, cert, dss, &self.algs)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.algs.supported_schemes()
    }
}

/// Certificate verifier for `sslmode=verify-ca`: validates certificate chain against the CA root
/// store while skipping hostname/SNI identity verification (matches libpq `verify-ca`).
#[derive(Debug)]
struct CaOnlyVerifier {
    inner: Arc<tokio_rustls::rustls::client::WebPkiServerVerifier>,
}

impl ServerCertVerifier for CaOnlyVerifier {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        intermediates: &[CertificateDer<'_>],
        server_name: &ServerName<'_>,
        ocsp_response: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, tokio_rustls::rustls::Error> {
        match self.inner.verify_server_cert(
            end_entity,
            intermediates,
            server_name,
            ocsp_response,
            now,
        ) {
            Ok(v) => Ok(v),
            Err(tokio_rustls::rustls::Error::InvalidCertificate(
                tokio_rustls::rustls::CertificateError::NotValidForName
                | tokio_rustls::rustls::CertificateError::NotValidForNameContext { .. },
            )) => Ok(ServerCertVerified::assertion()),
            Err(e) => Err(e),
        }
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, tokio_rustls::rustls::Error> {
        self.inner.verify_tls12_signature(message, cert, dss)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, tokio_rustls::rustls::Error> {
        self.inner.verify_tls13_signature(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.inner.supported_verify_schemes()
    }
}

fn build_root_store(sslrootcert: Option<&str>) -> Result<RootCertStore, WireError> {
    let mut store = RootCertStore::empty();
    if let Some(path) = sslrootcert {
        let file = File::open(path).map_err(|e| {
            WireError::Protocol(format!("failed to open sslrootcert {path:?}: {e}"))
        })?;
        let mut reader = BufReader::new(file);
        let certs: Vec<CertificateDer<'static>> = rustls_pemfile::certs(&mut reader)
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| {
                WireError::Protocol(format!("invalid PEM in sslrootcert {path:?}: {e}"))
            })?;
        if certs.is_empty() {
            return Err(WireError::Protocol(format!(
                "sslrootcert {path:?} contains no PEM certificates"
            )));
        }
        let (added, _ignored) = store.add_parsable_certificates(certs);
        if added == 0 {
            return Err(WireError::Protocol(format!(
                "sslrootcert {path:?} had no valid X.509 certificates"
            )));
        }
    } else {
        store.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    }
    Ok(store)
}

pub(crate) fn build_tls_config(config: &PgConfig) -> Result<Arc<ClientConfig>, WireError> {
    let provider = Arc::new(tokio_rustls::rustls::crypto::ring::default_provider());
    let mut tls_cfg = match config.sslmode {
        SslMode::VerifyFull => {
            let roots = build_root_store(config.sslrootcert.as_deref())?;
            ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .with_root_certificates(roots)
                .with_no_client_auth()
        }
        SslMode::VerifyCa => {
            let roots = Arc::new(build_root_store(config.sslrootcert.as_deref())?);
            let webpki = tokio_rustls::rustls::client::WebPkiServerVerifier::builder_with_provider(
                roots,
                Arc::clone(&provider),
            )
            .build()
            .map_err(|e| WireError::Protocol(format!("TLS verifier error: {e}")))?;
            ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(CaOnlyVerifier { inner: webpki }))
                .with_no_client_auth()
        }
        SslMode::Require if config.sslrootcert.is_some() => {
            let roots = Arc::new(build_root_store(config.sslrootcert.as_deref())?);
            let webpki = tokio_rustls::rustls::client::WebPkiServerVerifier::builder_with_provider(
                roots,
                Arc::clone(&provider),
            )
            .build()
            .map_err(|e| WireError::Protocol(format!("TLS verifier error: {e}")))?;
            ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(CaOnlyVerifier { inner: webpki }))
                .with_no_client_auth()
        }
        SslMode::Disable | SslMode::Allow | SslMode::Prefer | SslMode::Require => {
            let algs = provider.signature_verification_algorithms;
            ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(NoCertVerifier { algs }))
                .with_no_client_auth()
        }
    };
    if config.sslnegotiation == SslNegotiation::Direct {
        // PostgreSQL 17/18 direct TLS requires ALPN protocol identifier `"postgresql"`.
        tls_cfg.alpn_protocols = vec![b"postgresql".to_vec()];
    }
    Ok(Arc::new(tls_cfg))
}

fn server_name_for_host(host: &str) -> Result<ServerName<'static>, WireError> {
    let bare = host.trim_start_matches('[').trim_end_matches(']');
    ServerName::try_from(bare.to_owned())
        .map_err(|e| WireError::InvalidDsn(format!("invalid TLS server name {bare:?}: {e}")))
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

/// Open a transport stream to `host` obeying `sslmode`, `sslrootcert`, and `sslnegotiation`.
pub(crate) async fn connect_stream(
    host: &PgHost,
    config: &PgConfig,
    force_tls: bool,
) -> Result<PgStream, WireError> {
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
                let sock_path = PathBuf::from(dir).join(format!(".s.PGSQL.{port}"));
                let stream = UnixStream::connect(&sock_path).await?;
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
            let mut tcp = TcpStream::connect(&addr).await?;
            tcp.set_nodelay(true)?;

            let want_tls = force_tls
                || matches!(
                    config.sslmode,
                    SslMode::Prefer | SslMode::Require | SslMode::VerifyCa | SslMode::VerifyFull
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
                let tls_cfg = build_tls_config(config)?;
                let connector = TlsConnector::from(tls_cfg);
                let sni = server_name_for_host(h)?;
                let tls = connector.connect(sni, tcp).await.map_err(|e| {
                    WireError::Protocol(format!("direct TLS handshake failed: {e}"))
                })?;
                return Ok(PgStream::Tls(Box::new(tls)));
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

            let tls_cfg = build_tls_config(config)?;
            let connector = TlsConnector::from(tls_cfg);
            let sni = server_name_for_host(h)?;
            let tls = connector
                .connect(sni, tcp)
                .await
                .map_err(|e| WireError::Protocol(format!("TLS handshake failed: {e}")))?;
            Ok(PgStream::Tls(Box::new(tls)))
        }
    }
}

/// Send an out-of-band PostgreSQL `CancelRequest` over TCP or Unix socket.
pub(crate) async fn send_cancel_request_to_host(host: &PgHost, pid: i32, secret_key: i32) {
    let mut buf = bytes::BytesMut::with_capacity(16);
    postgres_protocol::message::frontend::cancel_request(pid, secret_key, &mut buf);
    match host {
        PgHost::Tcp { host: h, port } => {
            if let Ok(mut tcp) = TcpStream::connect(format!("{h}:{port}")).await {
                let _ = tcp.write_all(&buf).await;
                let _ = tcp.flush().await;
            }
        }
        PgHost::Unix { dir, port } => {
            #[cfg(unix)]
            {
                let sock_path = PathBuf::from(dir).join(format!(".s.PGSQL.{port}"));
                if let Ok(mut sock) = UnixStream::connect(&sock_path).await {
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
