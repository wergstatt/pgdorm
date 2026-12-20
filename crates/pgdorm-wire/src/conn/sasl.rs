//! SASL (`SCRAM-SHA-256`, `SCRAM-SHA-256-PLUS`, `OAUTHBEARER`) and `pg_saslprep` helpers.

use std::borrow::Cow;

use fallible_iterator::FallibleIterator;
use postgres_protocol::authentication::sasl::{
    ChannelBinding, ScramSha256, SCRAM_SHA_256, SCRAM_SHA_256_PLUS,
};
use postgres_protocol::message::backend::AuthenticationSaslBody;
use postgres_protocol::message::frontend;
use unicode_normalization::UnicodeNormalization;

use super::PgConn;
use crate::config::{ChannelBindingMode, PgConfig};
use crate::error::WireError;

const OAUTHBEARER: &str = "OAUTHBEARER";

pub(super) enum SaslState {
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

pub(super) fn validate_oauth_token(token: &str) -> Result<(), WireError> {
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

impl PgConn {
    pub(super) async fn resolve_password(config: &PgConfig) -> Result<String, WireError> {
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

    pub(super) async fn start_sasl_auth(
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

    pub(super) async fn handle_sasl_continue(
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

    pub(super) fn handle_sasl_final(
        sasl: &mut Option<SaslState>,
        data: &[u8],
    ) -> Result<(), WireError> {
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

    pub(super) fn ensure_sasl_complete(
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

    pub(super) fn attach_oauth_discovery(err: &mut WireError, oauth_error: Option<String>) {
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
}
