//! TCP, TLS (PG SSLRequest + PG 17/18 direct ALPN + mTLS + RFC 5929 channel binding), and Unix sockets.

use std::fs::File;
use std::future::Future;
use std::io::BufReader;
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;

use rustls_pki_types::{CertificateDer, PrivateKeyDer, ServerName, UnixTime};
use sha2::{Digest, Sha256, Sha384, Sha512};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadBuf};
use tokio::net::TcpStream;
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio_rustls::rustls::client::danger::{
    HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier,
};
use tokio_rustls::rustls::client::WantsClientCert;
use tokio_rustls::rustls::{
    ClientConfig, ConfigBuilder, DigitallySignedStruct, RootCertStore, SignatureScheme,
};
use tokio_rustls::TlsConnector;

use crate::config::{PgConfig, PgHost, SslMode, SslNegotiation, SslRootCert};
use crate::error::WireError;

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

/// DER-encoded OIDs for X.509 signature algorithms requiring SHA-384 or SHA-512 per RFC 5929 §4.1.
const OID_SHA384_WITH_RSA: &[u8] = &[0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x0c];
const OID_ECDSA_WITH_SHA384: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x03];
const OID_SHA512_WITH_RSA: &[u8] = &[0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x0d];
const OID_ECDSA_WITH_SHA512: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x04];

/// Parse a single DER TLV element, returning `(tag, value_slice, remainder)`.
fn der_read_tlv(input: &[u8]) -> Option<(u8, &[u8], &[u8])> {
    let (&tag, rest) = input.split_first()?;
    let (&len_byte, rest) = rest.split_first()?;
    let (len, rest) = if len_byte & 0x80 == 0 {
        (len_byte as usize, rest)
    } else {
        let num_bytes = (len_byte & 0x7f) as usize;
        if num_bytes == 0 || num_bytes > 4 || rest.len() < num_bytes {
            return None;
        }
        let mut len = 0usize;
        for &b in &rest[..num_bytes] {
            len = (len << 8) | (b as usize);
        }
        (len, &rest[num_bytes..])
    };
    if rest.len() < len {
        return None;
    }
    Some((tag, &rest[..len], &rest[len..]))
}

/// Extract the outer `Certificate.signatureAlgorithm.algorithm` OID bytes from an X.509 DER cert.
fn extract_cert_sig_alg_oid(cert_der: &[u8]) -> Option<&[u8]> {
    let (tag, cert_seq, _) = der_read_tlv(cert_der)?;
    if tag != 0x30 {
        return None;
    }
    // 1st element: tbsCertificate (SEQUENCE)
    let (_, _, after_tbs) = der_read_tlv(cert_seq)?;
    // 2nd element: signatureAlgorithm (AlgorithmIdentifier SEQUENCE)
    let (alg_tag, alg_seq, _) = der_read_tlv(after_tbs)?;
    if alg_tag != 0x30 {
        return None;
    }
    // 1st element of AlgorithmIdentifier: algorithm OBJECT IDENTIFIER (tag 0x06)
    let (oid_tag, oid_bytes, _) = der_read_tlv(alg_seq)?;
    if oid_tag != 0x06 {
        return None;
    }
    Some(oid_bytes)
}

/// Hash a DER-encoded X.509 certificate according to RFC 5929 §4.1 (`tls-server-end-point`).
/// Uses SHA-384 / SHA-512 when the certificate's own signature algorithm is SHA-384 / SHA-512,
/// and falls back to SHA-256 for SHA-256, MD5, SHA-1, EdDSA, and other algorithms.
pub(crate) fn tls_server_end_point_digest(cert_der: &[u8]) -> Vec<u8> {
    match extract_cert_sig_alg_oid(cert_der) {
        Some(OID_SHA384_WITH_RSA | OID_ECDSA_WITH_SHA384) => Sha384::digest(cert_der).to_vec(),
        Some(OID_SHA512_WITH_RSA | OID_ECDSA_WITH_SHA512) => Sha512::digest(cert_der).to_vec(),
        _ => Sha256::digest(cert_der).to_vec(),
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

fn build_root_store(root_cert: &SslRootCert) -> Result<RootCertStore, WireError> {
    let mut store = RootCertStore::empty();
    match root_cert {
        SslRootCert::File(path) => {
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
        }
        SslRootCert::System => {
            let loaded = rustls_native_certs::load_native_certs();
            let (added, _ignored) = store.add_parsable_certificates(loaded.certs);
            if added == 0 {
                return Err(WireError::Protocol(format!(
                    "sslrootcert=system found no valid OS root certificates (errors: {:?})",
                    loaded.errors
                )));
            }
        }
        SslRootCert::WebPki => {
            store.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
        }
    }
    Ok(store)
}

type ClientCertIdentity = (Vec<CertificateDer<'static>>, PrivateKeyDer<'static>);

fn load_client_identity(
    sslcert: Option<&str>,
    sslkey: Option<&str>,
) -> Result<Option<ClientCertIdentity>, WireError> {
    let (Some(cert_path), Some(key_path)) = (sslcert, sslkey) else {
        return Ok(None);
    };
    let cert_file = File::open(cert_path)
        .map_err(|e| WireError::Protocol(format!("failed to open sslcert {cert_path:?}: {e}")))?;
    let mut cert_reader = BufReader::new(cert_file);
    let certs: Vec<CertificateDer<'static>> = rustls_pemfile::certs(&mut cert_reader)
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| WireError::Protocol(format!("invalid PEM in sslcert {cert_path:?}: {e}")))?;
    if certs.is_empty() {
        return Err(WireError::Protocol(format!(
            "sslcert {cert_path:?} contains no PEM certificates"
        )));
    }

    let key_file = File::open(key_path)
        .map_err(|e| WireError::Protocol(format!("failed to open sslkey {key_path:?}: {e}")))?;
    let mut key_reader = BufReader::new(key_file);
    let key = rustls_pemfile::private_key(&mut key_reader)
        .map_err(|e| WireError::Protocol(format!("invalid PEM in sslkey {key_path:?}: {e}")))?
        .ok_or_else(|| {
            WireError::Protocol(format!("sslkey {key_path:?} contains no PEM private key"))
        })?;
    Ok(Some((certs, key)))
}

fn finish_client_config(
    builder: ConfigBuilder<ClientConfig, WantsClientCert>,
    client_identity: Option<ClientCertIdentity>,
) -> Result<ClientConfig, WireError> {
    match client_identity {
        Some((certs, key)) => builder
            .with_client_auth_cert(certs, key)
            .map_err(|e| WireError::Protocol(format!("mTLS client certificate error: {e}"))),
        None => Ok(builder.with_no_client_auth()),
    }
}

pub(crate) fn build_tls_config(config: &PgConfig) -> Result<Arc<ClientConfig>, WireError> {
    let provider = Arc::new(tokio_rustls::rustls::crypto::ring::default_provider());
    let client_identity =
        load_client_identity(config.sslcert.as_deref(), config.sslkey.as_deref())?;

    let mut tls_cfg = match config.sslmode {
        SslMode::VerifyFull => {
            let roots = build_root_store(&config.sslrootcert)?;
            let builder = ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .with_root_certificates(roots);
            finish_client_config(builder, client_identity)?
        }
        SslMode::VerifyCa => {
            let roots = Arc::new(build_root_store(&config.sslrootcert)?);
            let webpki = tokio_rustls::rustls::client::WebPkiServerVerifier::builder_with_provider(
                roots,
                Arc::clone(&provider),
            )
            .build()
            .map_err(|e| WireError::Protocol(format!("TLS verifier error: {e}")))?;
            let builder = ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(CaOnlyVerifier { inner: webpki }));
            finish_client_config(builder, client_identity)?
        }
        SslMode::Require if !matches!(config.sslrootcert, SslRootCert::WebPki) => {
            let roots = Arc::new(build_root_store(&config.sslrootcert)?);
            let webpki = tokio_rustls::rustls::client::WebPkiServerVerifier::builder_with_provider(
                roots,
                Arc::clone(&provider),
            )
            .build()
            .map_err(|e| WireError::Protocol(format!("TLS verifier error: {e}")))?;
            let builder = ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(CaOnlyVerifier { inner: webpki }));
            finish_client_config(builder, client_identity)?
        }
        SslMode::Disable | SslMode::Allow | SslMode::Prefer | SslMode::Require => {
            let algs = provider.signature_verification_algorithms;
            let builder = ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(NoCertVerifier { algs }));
            finish_client_config(builder, client_identity)?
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

/// Open a transport stream to `host` obeying `sslmode`, `sslrootcert`, `sslcert`/`sslkey`,
/// `sslnegotiation`, and `connect_timeout`.
pub(crate) async fn connect_stream(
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
    })
    .await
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

#[cfg(test)]
mod tests {
    use sha2::{Digest, Sha256, Sha384, Sha512};

    use super::{
        tls_server_end_point_digest, OID_ECDSA_WITH_SHA384, OID_ECDSA_WITH_SHA512,
        OID_SHA384_WITH_RSA, OID_SHA512_WITH_RSA,
    };

    fn synthetic_cert_with_oid(oid: &[u8]) -> Vec<u8> {
        let mut alg_seq = vec![0x06, oid.len() as u8];
        alg_seq.extend_from_slice(oid);
        let mut inner = vec![0x30, 0x02, 0x05, 0x00]; // tiny tbsCertificate SEQUENCE
        inner.push(0x30);
        inner.push(alg_seq.len() as u8);
        inner.extend_from_slice(&alg_seq);
        let mut cert = vec![0x30, inner.len() as u8];
        cert.extend_from_slice(&inner);
        cert
    }

    #[test]
    fn rfc5929_selects_hash_from_signature_algorithm_oid() {
        let sha384_rsa = synthetic_cert_with_oid(OID_SHA384_WITH_RSA);
        assert_eq!(
            tls_server_end_point_digest(&sha384_rsa),
            Sha384::digest(&sha384_rsa).to_vec()
        );

        let sha384_ecdsa = synthetic_cert_with_oid(OID_ECDSA_WITH_SHA384);
        assert_eq!(
            tls_server_end_point_digest(&sha384_ecdsa),
            Sha384::digest(&sha384_ecdsa).to_vec()
        );

        let sha512_rsa = synthetic_cert_with_oid(OID_SHA512_WITH_RSA);
        assert_eq!(
            tls_server_end_point_digest(&sha512_rsa),
            Sha512::digest(&sha512_rsa).to_vec()
        );

        let sha512_ecdsa = synthetic_cert_with_oid(OID_ECDSA_WITH_SHA512);
        assert_eq!(
            tls_server_end_point_digest(&sha512_ecdsa),
            Sha512::digest(&sha512_ecdsa).to_vec()
        );

        // SHA-1 / SHA-256 / Ed25519 fall back to SHA-256 per RFC 5929 §4.1
        let sha1_oid = &[0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x05];
        let sha1_cert = synthetic_cert_with_oid(sha1_oid);
        assert_eq!(
            tls_server_end_point_digest(&sha1_cert),
            Sha256::digest(&sha1_cert).to_vec()
        );
    }
}
