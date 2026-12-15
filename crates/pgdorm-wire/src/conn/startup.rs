//! Startup handshake, SCRAM-SHA-256 / SCRAM-SHA-256-PLUS / MD5 / cleartext auth, and version parsing.

use fallible_iterator::FallibleIterator;
use pgdorm_ir::PgCapabilities;
use postgres_protocol::authentication::md5_hash;
use postgres_protocol::authentication::sasl::{
    ChannelBinding, ScramSha256, SCRAM_SHA_256, SCRAM_SHA_256_PLUS,
};
use postgres_protocol::message::backend::{AuthenticationSaslBody, Message};
use postgres_protocol::message::frontend;

use super::{format_config_search_path_option, parse_pg_error, PgConn};
use crate::config::{ChannelBindingMode, PgConfig, PoolMode};
use crate::error::WireError;

impl PgConn {
    fn unsupported_auth_error(method: &str) -> WireError {
        WireError::Protocol(format!(
            "unsupported PostgreSQL authentication method ({method}); \
             pgdorm supports SCRAM-SHA-256, SCRAM-SHA-256-PLUS, MD5, cleartext, and trust"
        ))
    }

    async fn resolve_password(config: &PgConfig) -> Result<String, WireError> {
        match &config.password_provider {
            Some(provider) => provider().await,
            None => Ok(config.password.clone()),
        }
    }

    fn build_startup_params(&self, config: &PgConfig) -> Vec<(&'static str, String)> {
        let mut params = vec![
            ("user", config.user.clone()),
            ("database", config.database.clone()),
            ("client_encoding", "UTF8".to_string()),
            ("TimeZone", "UTC".to_string()),
        ];
        if let Some(app_name) = &config.application_name {
            params.push(("application_name", app_name.clone()));
        }
        // PgBouncer rejects `-c search_path=...` startup options (08P01); keep explicit DSN `?options=...`.
        let sp_opt = if self.pool_mode == PoolMode::Direct {
            format_config_search_path_option(config)
        } else {
            None
        };
        let merged_options = match (&config.options, sp_opt) {
            (Some(opts), Some(sp)) => Some(format!("{opts} {sp}")),
            (None, Some(sp)) => Some(sp),
            (Some(opts), None) => Some(opts.clone()),
            (None, None) => None,
        };
        if let Some(opts) = merged_options {
            params.push(("options", opts));
        }
        params
    }

    fn select_sasl_mechanism(
        &self,
        config: &PgConfig,
        has_scram: bool,
        has_scram_plus: bool,
    ) -> Result<(&'static str, ChannelBinding, bool), WireError> {
        match config.channel_binding {
            ChannelBindingMode::Require => {
                if !self.tls_active {
                    return Err(WireError::Protocol(
                        "channel_binding=require cannot be satisfied without TLS".into(),
                    ));
                }
                if !has_scram_plus {
                    return Err(WireError::Protocol(
                        "channel_binding=require failed: server did not offer SCRAM-SHA-256-PLUS"
                            .into(),
                    ));
                }
                let digest = self.stream.tls_server_end_point_hash()?.ok_or_else(|| {
                    WireError::Protocol(
                        "channel_binding=require failed: missing TLS server certificate".into(),
                    )
                })?;
                Ok((
                    SCRAM_SHA_256_PLUS,
                    ChannelBinding::tls_server_end_point(digest),
                    true,
                ))
            }
            ChannelBindingMode::Prefer => {
                if self.tls_active && has_scram_plus {
                    if let Some(digest) = self.stream.tls_server_end_point_hash()? {
                        return Ok((
                            SCRAM_SHA_256_PLUS,
                            ChannelBinding::tls_server_end_point(digest),
                            true,
                        ));
                    }
                }
                if !has_scram {
                    return Err(WireError::Protocol(
                        "server does not offer SCRAM-SHA-256".into(),
                    ));
                }
                Ok((SCRAM_SHA_256, ChannelBinding::unrequested(), false))
            }
            ChannelBindingMode::Disable => {
                if !has_scram {
                    return Err(WireError::Protocol(
                        "server does not offer SCRAM-SHA-256".into(),
                    ));
                }
                // RFC 5802: `n,,` tells PostgreSQL the client intentionally disabled
                // channel binding (sending `y,,` on a TLS server triggers 28000).
                Ok((SCRAM_SHA_256, ChannelBinding::unsupported(), false))
            }
        }
    }

    async fn start_sasl_auth(
        &mut self,
        config: &PgConfig,
        body: &AuthenticationSaslBody,
    ) -> Result<ScramSha256, WireError> {
        let mut mechs = body.mechanisms();
        let mut has_scram = false;
        let mut has_scram_plus = false;
        while let Some(m) = mechs
            .next()
            .map_err(|e| WireError::Protocol(format!("SASL mech error: {e}")))?
        {
            if m == SCRAM_SHA_256_PLUS {
                has_scram_plus = true;
            } else if m == SCRAM_SHA_256 {
                has_scram = true;
            }
        }
        let (mech, cb, used_cb) = self.select_sasl_mechanism(config, has_scram, has_scram_plus)?;
        let password = Self::resolve_password(config).await?;
        let state = ScramSha256::new(password.as_bytes(), cb);
        self.write_buf.clear();
        frontend::sasl_initial_response(mech, state.message(), &mut self.write_buf)?;
        self.flush_write().await?;
        self.channel_binding_used = used_cb;
        Ok(state)
    }

    pub(super) async fn startup(&mut self, config: &PgConfig) -> Result<(), WireError> {
        let params = self.build_startup_params(config);
        self.write_buf.clear();
        frontend::startup_message(
            params.iter().map(|(k, v)| (*k, v.as_str())),
            &mut self.write_buf,
        )?;
        self.flush_write().await?;

        let mut scram: Option<ScramSha256> = None;
        let mut server_version_num: Option<u32> = None;

        loop {
            match self.read_message().await? {
                Message::AuthenticationOk | Message::NoticeResponse(_) => {}
                Message::AuthenticationCleartextPassword => {
                    let password = Self::resolve_password(config).await?;
                    self.write_buf.clear();
                    frontend::password_message(password.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationMd5Password(body) => {
                    let password = Self::resolve_password(config).await?;
                    let hash = md5_hash(config.user.as_bytes(), password.as_bytes(), body.salt());
                    self.write_buf.clear();
                    frontend::password_message(hash.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSasl(body) => {
                    scram = Some(self.start_sasl_auth(config, &body).await?);
                }
                Message::AuthenticationSaslContinue(body) => {
                    let state = scram
                        .as_mut()
                        .ok_or_else(|| WireError::Protocol("unexpected SASL continue".into()))?;
                    state.update(body.data())?;
                    self.write_buf.clear();
                    frontend::sasl_response(state.message(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSaslFinal(body) => {
                    let state = scram
                        .as_mut()
                        .ok_or_else(|| WireError::Protocol("unexpected SASL final".into()))?;
                    state.finish(body.data())?;
                }
                Message::AuthenticationKerberosV5 => {
                    return Err(Self::unsupported_auth_error("KerberosV5"));
                }
                Message::AuthenticationScmCredential => {
                    return Err(Self::unsupported_auth_error("SCM credential"));
                }
                Message::AuthenticationGss => {
                    return Err(Self::unsupported_auth_error("GSSAPI"));
                }
                Message::AuthenticationGssContinue(_) => {
                    return Err(Self::unsupported_auth_error("GSSAPI continue"));
                }
                Message::AuthenticationSspi => {
                    return Err(Self::unsupported_auth_error("SSPI"));
                }
                Message::ParameterStatus(body) => {
                    if matches!(body.name(), Ok("server_version")) {
                        if let Ok(val) = body.value() {
                            self.server_version_str = val.to_owned();
                            server_version_num = parse_server_version_num(val);
                        }
                    }
                }
                Message::BackendKeyData(body) => {
                    self.backend_key = Some((body.process_id(), body.secret_key()));
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) => return Err(parse_pg_error(&err)),
                _ => {}
            }
        }

        if config.channel_binding == ChannelBindingMode::Require && !self.channel_binding_used {
            return Err(WireError::Protocol(
                "channel_binding=require failed: server did not authenticate with SCRAM-SHA-256-PLUS"
                    .into(),
            ));
        }

        let version = server_version_num
            .ok_or_else(|| WireError::Protocol("server did not report server_version".into()))?;
        self.capabilities = PgCapabilities::from_version_num(version)?;
        Ok(())
    }
}

/// Parse PostgreSQL `ParameterStatus("server_version")` (e.g. `"18.3"`, `"19.0 (Alpine)"`,
/// `"19devel"`, `"19beta1"`, `"18rc1"`) into PostgreSQL's `server_version_num` integer.
pub(super) fn parse_server_version_num(raw: &str) -> Option<u32> {
    let token = raw.split_whitespace().next()?;
    let mut parts = token.split('.');
    let major_digits: String = parts
        .next()?
        .chars()
        .take_while(|c| c.is_ascii_digit())
        .collect();
    if major_digits.is_empty() {
        return None;
    }
    let major: u32 = major_digits.parse().ok()?;
    let minor: u32 = parts
        .next()
        .and_then(|p| {
            let digits: String = p.chars().take_while(|c| c.is_ascii_digit()).collect();
            digits.parse().ok()
        })
        .unwrap_or(0);
    Some(major * 10_000 + minor)
}

#[cfg(test)]
mod tests {
    use super::parse_server_version_num;
    use crate::conn::format_search_path_option;

    #[test]
    fn parses_release_versions() {
        assert_eq!(parse_server_version_num("18.3"), Some(180_003));
        assert_eq!(parse_server_version_num("19.0 (Alpine)"), Some(190_000));
    }

    #[test]
    fn parses_pre_release_versions() {
        assert_eq!(parse_server_version_num("19devel"), Some(190_000));
        assert_eq!(parse_server_version_num("19beta1"), Some(190_000));
        assert_eq!(parse_server_version_num("18rc1"), Some(180_000));
    }

    #[test]
    fn escapes_search_path_quotes_and_backslashes() {
        assert_eq!(
            format_search_path_option(r#"my "weird"\schema"#),
            r#"-c search_path="my\ ""weird""\\schema",public"#
        );
    }
}
