//! Startup handshake, SCRAM-SHA-256 / SCRAM-SHA-256-PLUS / MD5 / cleartext auth, and version parsing.

use std::borrow::Cow;

use fallible_iterator::FallibleIterator;
use pgdorm_ir::PgCapabilities;
use postgres_protocol::authentication::md5_hash;
use postgres_protocol::authentication::sasl::{
    ChannelBinding, ScramSha256, SCRAM_SHA_256, SCRAM_SHA_256_PLUS,
};
use postgres_protocol::message::backend::{AuthenticationSaslBody, Message};
use postgres_protocol::message::frontend;
use unicode_normalization::UnicodeNormalization;

use super::{format_config_search_path_option, parse_pg_error, PgConn};
use crate::config::{ChannelBindingMode, PgConfig, PoolMode};
use crate::error::WireError;

const OAUTHBEARER: &str = "OAUTHBEARER";

enum SaslState {
    Scram(ScramSha256),
    ScramDone,
    OAuthBearer { error_ack_sent: bool },
}

fn is_saslprep_mapped_to_nothing(ch: char) -> bool {
    matches!(
        ch as u32,
        0x00AD
            | 0x034F
            | 0x1806
            | 0x180B..=0x180D
            | 0x200B..=0x200D
            | 0x2060
            | 0xFE00..=0xFE0F
            | 0xFEFF
    )
}

fn is_saslprep_non_ascii_space(ch: char) -> bool {
    matches!(
        ch as u32,
        0x00A0 | 0x1680 | 0x2000..=0x200A | 0x202F | 0x205F | 0x3000
    )
}

fn is_saslprep_prohibited(ch: char) -> bool {
    let cp = ch as u32;
    is_saslprep_non_ascii_space(ch)
        || matches!(
            cp,
            0x0000..=0x001F
                | 0x007F..=0x009F
                | 0x0340..=0x0341
                | 0x06DD
                | 0x070F
                | 0x180E
                | 0x200C..=0x200F
                | 0x2028..=0x202E
                | 0x2060..=0x2063
                | 0x206A..=0x206F
                | 0x2FF0..=0x2FFB
                | 0xE000..=0xF8FF
                | 0xFDD0..=0xFDEF
                | 0xFEFF
                | 0xFFF9..=0xFFFD
                | 0x1D173..=0x1D17A
                | 0xE0001
                | 0xE0020..=0xE007F
                | 0xF0000..=0xFFFFD
                | 0x100000..=0x10FFFD
        )
        || (cp & 0xFFFE) == 0xFFFE
}

/// Normalize a SCRAM password matching PostgreSQL's `pg_saslprep` (`src/common/saslprep.c`):
/// maps RFC 4013 B.1/C.1.2, applies modern Unicode NFKC (so post-Unicode-3.2 characters such as
/// emoji still normalize surrounding NFD/NBSP sequences), and falls back to raw bytes if any
/// prohibited code point remains.
pub(super) fn pg_saslprep(input: &str) -> Cow<'_, str> {
    if input.is_ascii() {
        return Cow::Borrowed(input);
    }
    let mut mapped = String::with_capacity(input.len());
    for ch in input.chars() {
        if is_saslprep_mapped_to_nothing(ch) {
            continue;
        }
        if is_saslprep_non_ascii_space(ch) {
            mapped.push(' ');
        } else {
            mapped.push(ch);
        }
    }
    let normalized: String = mapped.nfkc().collect();
    if normalized.chars().any(is_saslprep_prohibited) {
        return Cow::Borrowed(input);
    }
    Cow::Owned(normalized)
}

impl PgConn {
    fn unsupported_auth_error(method: &str) -> WireError {
        WireError::Protocol(format!(
            "unsupported PostgreSQL authentication method ({method}); \
             pgdorm supports SCRAM-SHA-256, SCRAM-SHA-256-PLUS, OAUTHBEARER, MD5, cleartext, and trust"
        ))
    }

    async fn resolve_password(config: &PgConfig) -> Result<String, WireError> {
        match &config.password_provider {
            Some(provider) => provider().await,
            None => Ok(config.password.clone()),
        }
    }

    async fn resolve_oauth_token(config: &PgConfig) -> Result<String, WireError> {
        let token = match (&config.oauth_token_provider, &config.oauth_token) {
            (Some(provider), _) => provider().await?,
            (None, Some(tok)) => tok.clone(),
            (None, None) => {
                return Err(WireError::Protocol(
                    "server requested OAUTHBEARER authentication, but no oauth_token was configured"
                        .into(),
                ));
            }
        };
        validate_oauth_token(&token)?;
        Ok(token)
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

    async fn start_oauthbearer_auth(&mut self, config: &PgConfig) -> Result<SaslState, WireError> {
        if config.channel_binding == ChannelBindingMode::Require {
            return Err(WireError::Protocol(
                "channel_binding=require is not supported with OAUTHBEARER authentication".into(),
            ));
        }
        let token = Self::resolve_oauth_token(config).await?;
        let payload = format!("n,,\x01auth=Bearer {token}\x01\x01");
        self.write_buf.clear();
        frontend::sasl_initial_response(OAUTHBEARER, payload.as_bytes(), &mut self.write_buf)?;
        self.flush_write().await?;
        self.channel_binding_used = false;
        Ok(SaslState::OAuthBearer {
            error_ack_sent: false,
        })
    }

    async fn start_sasl_auth(
        &mut self,
        config: &PgConfig,
        body: &AuthenticationSaslBody,
    ) -> Result<SaslState, WireError> {
        let mut mechs = body.mechanisms();
        let mut has_scram = false;
        let mut has_scram_plus = false;
        let mut has_oauth = false;
        while let Some(m) = mechs
            .next()
            .map_err(|e| WireError::Protocol(format!("SASL mech error: {e}")))?
        {
            match m {
                SCRAM_SHA_256_PLUS => has_scram_plus = true,
                SCRAM_SHA_256 => has_scram = true,
                OAUTHBEARER => has_oauth = true,
                _ => {}
            }
        }
        let has_oauth_cfg = config.oauth_token.is_some() || config.oauth_token_provider.is_some();
        if has_oauth && (has_oauth_cfg || (!has_scram && !has_scram_plus)) {
            return self.start_oauthbearer_auth(config).await;
        }
        let (mech, cb, used_cb) = self.select_sasl_mechanism(config, has_scram, has_scram_plus)?;
        let password = Self::resolve_password(config).await?;
        let prepared = pg_saslprep(&password);
        let state = ScramSha256::new(prepared.as_bytes(), cb);
        self.write_buf.clear();
        frontend::sasl_initial_response(mech, state.message(), &mut self.write_buf)?;
        self.flush_write().await?;
        self.channel_binding_used = used_cb;
        Ok(SaslState::Scram(state))
    }

    async fn handle_sasl_continue(
        &mut self,
        sasl: &mut Option<SaslState>,
        oauth_error: &mut Option<String>,
        data: &[u8],
    ) -> Result<(), WireError> {
        match sasl.as_mut() {
            Some(SaslState::Scram(state)) => {
                state.update(data)?;
                self.write_buf.clear();
                frontend::sasl_response(state.message(), &mut self.write_buf)?;
                self.flush_write().await
            }
            Some(SaslState::OAuthBearer { error_ack_sent }) => {
                if *error_ack_sent {
                    return Err(WireError::Protocol(
                        "unexpected duplicate OAUTHBEARER SASL continue".into(),
                    ));
                }
                *oauth_error = Some(String::from_utf8_lossy(data).into_owned());
                *error_ack_sent = true;
                self.write_buf.clear();
                frontend::sasl_response(b"\x01", &mut self.write_buf)?;
                self.flush_write().await
            }
            _ => Err(WireError::Protocol("unexpected SASL continue".into())),
        }
    }

    fn handle_sasl_final(sasl: &mut Option<SaslState>, data: &[u8]) -> Result<(), WireError> {
        match sasl.as_mut() {
            Some(SaslState::Scram(state)) => {
                state.finish(data)?;
                *sasl = Some(SaslState::ScramDone);
                Ok(())
            }
            Some(SaslState::OAuthBearer { .. }) => Err(WireError::Protocol(
                "unexpected AuthenticationSaslFinal during OAUTHBEARER authentication".into(),
            )),
            _ => Err(WireError::Protocol("unexpected SASL final".into())),
        }
    }

    fn ensure_sasl_complete(
        sasl: &Option<SaslState>,
        oauth_error: Option<&str>,
        msg_name: &str,
    ) -> Result<(), WireError> {
        match sasl {
            Some(SaslState::Scram(_)) => Err(WireError::Protocol(format!(
                "server sent {msg_name} before completing SASL authentication"
            ))),
            Some(SaslState::OAuthBearer {
                error_ack_sent: true,
            }) => {
                let extra = oauth_error.map_or_else(String::new, |p| format!(": {p}"));
                Err(WireError::Protocol(format!(
                    "server sent {msg_name} after OAUTHBEARER error challenge{extra}"
                )))
            }
            _ => Ok(()),
        }
    }

    fn attach_oauth_discovery(err: &mut WireError, oauth_error: Option<String>) {
        let Some(payload) = oauth_error else {
            return;
        };
        if let WireError::Postgres(ref mut pg) = err {
            pg.detail = match pg.detail.take() {
                Some(existing) if !existing.is_empty() => Some(format!("{existing}; {payload}")),
                _ => Some(payload),
            };
        }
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

fn validate_oauth_token(token: &str) -> Result<(), WireError> {
    if token.is_empty() {
        return Err(WireError::Protocol(
            "OAUTHBEARER token must not be empty".into(),
        ));
    }
    if token
        .chars()
        .any(|c| matches!(c, '\0' | '\x01' | '\r' | '\n') || c.is_whitespace())
    {
        return Err(WireError::Protocol(
            "OAUTHBEARER token contains invalid control or whitespace characters".into(),
        ));
    }
    Ok(())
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
    use super::{parse_server_version_num, pg_saslprep};
    use crate::conn::format_search_path_option;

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
