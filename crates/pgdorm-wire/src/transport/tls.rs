//! Rustls `ClientConfig` builders, certificate verifiers (`require`/`verify-ca`/`verify-full`), and mTLS loading.

use std::fs::File;
use std::io::BufReader;
use std::sync::Arc;

use rustls_pki_types::{CertificateDer, PrivateKeyDer, ServerName, UnixTime};
use tokio_rustls::rustls::client::danger::{
    HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier,
};
use tokio_rustls::rustls::client::WantsClientCert;
use tokio_rustls::rustls::{
    ClientConfig, ConfigBuilder, DigitallySignedStruct, RootCertStore, SignatureScheme,
};

use crate::config::{PgConfig, SslMode, SslNegotiation, SslRootCert};
use crate::error::WireError;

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
        SslRootCert::Default | SslRootCert::System => {
            let loaded = rustls_native_certs::load_native_certs();
            let (added, _ignored) = store.add_parsable_certificates(loaded.certs);
            if added == 0 {
                return Err(WireError::Protocol(format!(
                    "OS root certificate store yielded no valid certificates (errors: {:?})",
                    loaded.errors
                )));
            }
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

    let mut tls_cfg = match (config.sslmode, &config.sslrootcert) {
        (SslMode::VerifyFull, _) => {
            let roots = build_root_store(&config.sslrootcert)?;
            let builder = ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| WireError::Protocol(format!("TLS config error: {e}")))?
                .with_root_certificates(roots);
            finish_client_config(builder, client_identity)?
        }
        (SslMode::VerifyCa, _) | (SslMode::Require, SslRootCert::System | SslRootCert::File(_)) => {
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
        (SslMode::Disable | SslMode::Allow | SslMode::Prefer, _)
        | (SslMode::Require, SslRootCert::Default) => {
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

pub(super) fn server_name_for_host(host: &str) -> Result<ServerName<'static>, WireError> {
    let bare = host.trim_start_matches('[').trim_end_matches(']');
    ServerName::try_from(bare.to_owned())
        .map_err(|e| WireError::InvalidDsn(format!("invalid TLS server name {bare:?}: {e}")))
}
