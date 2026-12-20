//! Startup handshake, MD5/cleartext auth dispatch, and server version parsing.

use pgdorm_ir::PgCapabilities;
use postgres_protocol::authentication::md5_hash;
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;

use super::sasl::SaslState;
use super::{format_config_search_path_option, parse_pg_error, PgConn};
use crate::config::{ChannelBindingMode, PgConfig, PoolMode};
use crate::error::WireError;

impl PgConn {
    fn unsupported_auth_error(method: &str) -> WireError {
        WireError::Protocol(format!(
            "unsupported PostgreSQL authentication method ({method}); \
             pgdorm supports SCRAM-SHA-256, SCRAM-SHA-256-PLUS, OAUTHBEARER, MD5, cleartext, and trust"
        ))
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

    async fn send_password_auth(
        &mut self,
        config: &PgConfig,
        md5_salt: Option<[u8; 4]>,
    ) -> Result<(), WireError> {
        let password = Self::resolve_password(config).await?;
        let payload = match md5_salt {
            Some(salt) => md5_hash(config.user.as_bytes(), password.as_bytes(), salt),
            None => password,
        };
        self.write_buf.clear();
        frontend::password_message(payload.as_bytes(), &mut self.write_buf)?;
        self.flush_write().await
    }

    pub(super) async fn startup(&mut self, config: &PgConfig) -> Result<(), WireError> {
        let params = self.build_startup_params(config);
        self.write_buf.clear();
        frontend::startup_message(
            params.iter().map(|(k, v)| (*k, v.as_str())),
            &mut self.write_buf,
        )?;
        self.flush_write().await?;

        let mut sasl: Option<SaslState> = None;
        let mut oauth_error: Option<String> = None;
        let mut server_version_num: Option<u32> = None;

        loop {
            let msg = match self.read_message().await {
                Ok(m) => m,
                Err(err) => {
                    if let Some(payload) = oauth_error {
                        return Err(WireError::Protocol(format!(
                            "OAUTHBEARER authentication failed ({payload}): {err}"
                        )));
                    }
                    return Err(err);
                }
            };
            match msg {
                Message::AuthenticationOk => {
                    Self::ensure_sasl_complete(&sasl, oauth_error.as_deref(), "AuthenticationOk")?;
                }
                Message::NoticeResponse(_) => {}
                Message::AuthenticationCleartextPassword => {
                    self.send_password_auth(config, None).await?;
                }
                Message::AuthenticationMd5Password(body) => {
                    self.send_password_auth(config, Some(body.salt())).await?;
                }
                Message::AuthenticationSasl(body) => {
                    if sasl.is_some() {
                        return Err(WireError::Protocol(
                            "unexpected duplicate AuthenticationSasl".into(),
                        ));
                    }
                    sasl = Some(self.start_sasl_auth(config, &body).await?);
                }
                Message::AuthenticationSaslContinue(body) => {
                    self.handle_sasl_continue(&mut sasl, &mut oauth_error, body.data())
                        .await?;
                }
                Message::AuthenticationSaslFinal(body) => {
                    Self::handle_sasl_final(&mut sasl, body.data())?;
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
                    Self::ensure_sasl_complete(&sasl, oauth_error.as_deref(), "ReadyForQuery")?;
                    self.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) => {
                    let mut parsed = parse_pg_error(&err);
                    Self::attach_oauth_discovery(&mut parsed, oauth_error);
                    return Err(parsed);
                }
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
    use crate::conn::sasl::{pg_saslprep, validate_oauth_token};

    #[test]
    fn pg_saslprep_normalizes_post_unicode_3_2_and_falls_back_on_prohibited() {
        assert_eq!(pg_saslprep("plain-ascii"), "plain-ascii");
        // Post-Unicode-3.2 emoji + NFD e+acute + NBSP + soft hyphen
        assert_eq!(
            pg_saslprep("caf\u{0065}\u{0301}\u{00A0}\u{00AD}\u{1F418}"),
            "caf\u{00E9} \u{1F418}"
        );
        // Prohibited ASCII control character falls back to raw input bytes
        let bad_ctrl = "caf\u{0065}\u{0301}\x07";
        assert_eq!(pg_saslprep(bad_ctrl), bad_ctrl);
        // Prohibited private-use code point falls back to raw input bytes
        let bad_pua = "a\u{00A0}\u{E000}";
        assert_eq!(pg_saslprep(bad_pua), bad_pua);
    }

    #[test]
    fn oauth_token_validation_rejects_empty_and_control_chars() {
        assert!(validate_oauth_token("eyJhbGciOiJSUzI1NiJ9.payload.sig").is_ok());
        assert!(validate_oauth_token("").is_err());
        assert!(validate_oauth_token("tok with space").is_err());
        assert!(validate_oauth_token("tok\x01bad").is_err());
        assert!(validate_oauth_token("tok\nbad").is_err());
    }

    #[test]
    fn parses_release_and_prerelease_and_rejects_non_numeric_versions() {
        assert_eq!(parse_server_version_num("18.3"), Some(180_003));
        assert_eq!(parse_server_version_num("19.0 (Alpine)"), Some(190_000));
        assert_eq!(parse_server_version_num("19devel"), Some(190_000));
        assert_eq!(parse_server_version_num("19beta1"), Some(190_000));
        assert_eq!(parse_server_version_num("18rc1"), Some(180_000));
        assert_eq!(parse_server_version_num(""), None);
        assert_eq!(parse_server_version_num("devel"), None);
    }

    #[test]
    fn escapes_search_path_quotes_and_backslashes() {
        assert_eq!(
            format_search_path_option(r#"my "weird"\schema"#),
            r#"-c search_path="my\ ""weird""\\schema",public"#
        );
    }
}
