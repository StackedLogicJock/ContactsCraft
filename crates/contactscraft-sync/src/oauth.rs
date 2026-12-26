//! Pure-Rust OAuth2 PKCE (S256) and ephemeral `127.0.0.1:0` loopback callback listener.

use std::collections::HashMap;
use std::time::Duration;

use base64::Engine as _;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use chrono::{DateTime, Utc};
use contactscraft_core::ProviderKind;
use sha2::{Digest, Sha256};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use url::Url;
use uuid::Uuid;

use crate::types::{ProviderCredentials, SyncError};

/// OAuth2 PKCE code verifier and S256 challenge pair.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PkcePair {
    pub verifier: String,
    pub challenge: String,
    pub state: String,
}

impl PkcePair {
    /// Generate a cryptographically random PKCE S256 pair and CSRF `state` token.
    #[must_use]
    pub fn generate() -> Self {
        let mut raw = [0u8; 32];
        raw[..16].copy_from_slice(Uuid::new_v4().as_bytes());
        raw[16..].copy_from_slice(Uuid::new_v4().as_bytes());
        let verifier = URL_SAFE_NO_PAD.encode(raw);
        let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()));
        let state = URL_SAFE_NO_PAD.encode(Uuid::new_v4().as_bytes());
        Self {
            verifier,
            challenge,
            state,
        }
    }
}

/// Return the OAuth2 token endpoint URL for `provider`.
pub fn oauth_token_url(
    provider: ProviderKind,
    tenant_id: Option<&str>,
) -> Result<String, SyncError> {
    match provider {
        ProviderKind::Google => Ok("https://oauth2.googleapis.com/token".to_owned()),
        ProviderKind::M365 => {
            let tenant = tenant_id
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or("common");
            Ok(format!(
                "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
            ))
        }
        ProviderKind::ICloud | ProviderKind::MacOs | ProviderKind::Local => Err(
            SyncError::Unsupported("OAuth2 token endpoint is only supported for Google and M365"),
        ),
    }
}

/// Build a shared HTTP client for sync connectors with connect/request timeouts.
#[must_use]
pub fn build_sync_http_client() -> reqwest::Client {
    reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(45))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new())
}

/// Build a reusable HTTP client for OAuth2 token exchanges with a 30s timeout.
pub fn build_oauth_http_client() -> Result<reqwest::Client, SyncError> {
    reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(30))
        .build()
        .map_err(|e| SyncError::Http(format!("failed building OAuth HTTP client: {e}")))
}

/// Build the Google OAuth2 authorization URL with PKCE S256.
pub fn build_google_auth_url(
    client_id: &str,
    redirect_uri: &str,
    pkce: &PkcePair,
) -> Result<String, SyncError> {
    let mut url = Url::parse("https://accounts.google.com/o/oauth2/v2/auth")
        .map_err(|e| SyncError::Auth(e.to_string()))?;
    url.query_pairs_mut()
        .append_pair("client_id", client_id)
        .append_pair("redirect_uri", redirect_uri)
        .append_pair("response_type", "code")
        .append_pair(
            "scope",
            "openid email https://www.googleapis.com/auth/contacts",
        )
        .append_pair("access_type", "offline")
        .append_pair("prompt", "consent")
        .append_pair("code_challenge", &pkce.challenge)
        .append_pair("code_challenge_method", "S256")
        .append_pair("state", &pkce.state);
    Ok(url.into())
}

/// Build the Microsoft 365 / Entra ID OAuth2 authorization URL with PKCE S256.
pub fn build_m365_auth_url(
    client_id: &str,
    tenant_id: &str,
    redirect_uri: &str,
    pkce: &PkcePair,
) -> Result<String, SyncError> {
    let tenant = if tenant_id.trim().is_empty() {
        "common"
    } else {
        tenant_id.trim()
    };
    let mut url = Url::parse(&format!(
        "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize"
    ))
    .map_err(|e| SyncError::Auth(e.to_string()))?;
    url.query_pairs_mut()
        .append_pair("client_id", client_id)
        .append_pair("redirect_uri", redirect_uri)
        .append_pair("response_type", "code")
        .append_pair("response_mode", "query")
        .append_pair("scope", "offline_access User.Read Contacts.ReadWrite")
        .append_pair("code_challenge", &pkce.challenge)
        .append_pair("code_challenge_method", "S256")
        .append_pair("state", &pkce.state);
    Ok(url.into())
}

/// Ephemeral loopback listener waiting for a single `/callback` OAuth2 redirect.
pub struct LoopbackOAuthListener {
    listener: TcpListener,
    redirect_uri: String,
}

impl LoopbackOAuthListener {
    /// Bind an ephemeral `127.0.0.1:0` callback socket using `http://127.0.0.1:{port}/callback`.
    pub async fn bind() -> Result<Self, SyncError> {
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .map_err(|e| SyncError::Auth(format!("failed binding loopback socket: {e}")))?;
        let port = listener
            .local_addr()
            .map_err(|e| SyncError::Auth(e.to_string()))?
            .port();
        Ok(Self {
            listener,
            redirect_uri: format!("http://127.0.0.1:{port}/callback"),
        })
    }

    /// Bind an ephemeral `127.0.0.1:0` callback socket advertising `http://localhost:{port}/callback`
    /// (matching V1 OAuth app registrations for Microsoft Entra and Google).
    pub async fn bind_localhost() -> Result<Self, SyncError> {
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .map_err(|e| SyncError::Auth(format!("failed binding loopback socket: {e}")))?;
        let port = listener
            .local_addr()
            .map_err(|e| SyncError::Auth(e.to_string()))?
            .port();
        Ok(Self {
            listener,
            redirect_uri: format!("http://localhost:{port}/callback"),
        })
    }

    /// Return the redirect URI registered for this listener.
    #[must_use]
    pub fn redirect_uri(&self) -> &str {
        &self.redirect_uri
    }

    /// Wait for the OAuth2 redirect, ignoring `/favicon.ico` and empty speculative connects,
    /// verifying CSRF `state`, and returning the authorization code.
    pub async fn wait_for_code(
        self,
        expected_state: &str,
        timeout: Duration,
    ) -> Result<String, SyncError> {
        let deadline = tokio::time::Instant::now() + timeout;
        loop {
            let (mut socket, _addr) = tokio::time::timeout_at(deadline, self.listener.accept())
                .await
                .map_err(|_| SyncError::Auth("OAuth callback timed out".to_owned()))?
                .map_err(|e| SyncError::Auth(format!("OAuth accept failed: {e}")))?;

            let req = match read_http_headers(&mut socket).await {
                Ok(text) if !text.trim().is_empty() => text,
                _ => continue,
            };
            let request_line = req.lines().next().unwrap_or("");
            let target = request_line.split_whitespace().nth(1).unwrap_or("/");
            let parsed = match Url::parse(&format!("http://127.0.0.1{target}")) {
                Ok(u) => u,
                Err(_) => {
                    write_html_response(&mut socket, 400, "Invalid callback request").await;
                    continue;
                }
            };
            if parsed.path() != "/callback" {
                write_html_response(&mut socket, 404, "Not found").await;
                continue;
            }

            return handle_oauth_callback(&mut socket, &parsed, expected_state).await;
        }
    }
}

async fn read_http_headers(socket: &mut tokio::net::TcpStream) -> Result<String, SyncError> {
    const MAX_BYTES: usize = 16_384;
    let mut buf = Vec::with_capacity(2048);
    let mut chunk = [0u8; 2048];
    let read_deadline = tokio::time::Instant::now() + Duration::from_secs(5);
    loop {
        if buf.len() >= MAX_BYTES {
            break;
        }
        let n = tokio::time::timeout_at(read_deadline, socket.read(&mut chunk))
            .await
            .map_err(|_| SyncError::Auth("OAuth read timed out".to_owned()))?
            .map_err(|e| SyncError::Auth(format!("OAuth read failed: {e}")))?;
        if n == 0 {
            break;
        }
        let take = n.min(MAX_BYTES - buf.len());
        buf.extend_from_slice(&chunk[..take]);
        if buf.windows(4).any(|w| w == b"\r\n\r\n") {
            break;
        }
    }
    Ok(String::from_utf8_lossy(&buf).into_owned())
}

async fn handle_oauth_callback(
    socket: &mut tokio::net::TcpStream,
    parsed: &Url,
    expected_state: &str,
) -> Result<String, SyncError> {
    let params: HashMap<String, String> = parsed.query_pairs().into_owned().collect();
    if let Some(err) = params.get("error") {
        let detail = params
            .get("error_description")
            .map(String::as_str)
            .filter(|d| !d.trim().is_empty())
            .map(|d| format!("{err}: {d}"))
            .unwrap_or_else(|| err.clone());
        write_html_response(socket, 400, "Sign-in failed").await;
        return Err(SyncError::Auth(format!("OAuth error: {detail}")));
    }
    let got_state = params.get("state").map(String::as_str).unwrap_or("");
    if got_state != expected_state {
        write_html_response(socket, 400, "Invalid OAuth state").await;
        return Err(SyncError::Auth("invalid OAuth state".to_owned()));
    }
    let Some(code) = params.get("code").filter(|c| !c.is_empty()) else {
        write_html_response(socket, 400, "Missing authorization code").await;
        return Err(SyncError::Auth("missing authorization code".to_owned()));
    };

    write_html_response(
        socket,
        200,
        "Connected to ContactsCraft. You may close this tab.",
    )
    .await;
    Ok(code.clone())
}

fn escape_html(raw: &str) -> String {
    raw.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}

async fn write_html_response(socket: &mut tokio::net::TcpStream, status: u16, message: &str) {
    let reason = match status {
        200 => "OK",
        404 => "Not Found",
        _ => "Bad Request",
    };
    let escaped = escape_html(message);
    let body = format!(
        "<html><body style='font-family:system-ui;padding:32px'><h2>{escaped}</h2></body></html>"
    );
    let resp = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let _ = socket.write_all(resp.as_bytes()).await;
    let _ = socket.shutdown().await;
}

/// Parameters for exchanging an authorization code for OAuth2 tokens.
pub struct TokenExchangeParams<'a> {
    pub token_url: &'a str,
    pub client_id: &'a str,
    pub client_secret: Option<&'a str>,
    pub tenant_id: Option<&'a str>,
    pub code: &'a str,
    pub verifier: &'a str,
    pub redirect_uri: &'a str,
    pub scope: Option<&'a str>,
    pub now: DateTime<Utc>,
}

/// Exchange an authorization code for `ProviderCredentials::OAuth2`.
pub async fn exchange_oauth_code(
    client: &reqwest::Client,
    params: TokenExchangeParams<'_>,
) -> Result<ProviderCredentials, SyncError> {
    let mut form = vec![
        ("client_id", params.client_id),
        ("code", params.code),
        ("code_verifier", params.verifier),
        ("grant_type", "authorization_code"),
        ("redirect_uri", params.redirect_uri),
    ];
    if let Some(secret) = params.client_secret.filter(|s| !s.is_empty()) {
        form.push(("client_secret", secret));
    }
    if let Some(scope) = params.scope.filter(|s| !s.is_empty()) {
        form.push(("scope", scope));
    }

    let resp = client
        .post(params.token_url)
        .form(&form)
        .send()
        .await
        .map_err(|e| SyncError::Auth(format!("token exchange request failed: {e}")))?;
    if !resp.status().is_success() {
        return Err(format_oauth_error("token exchange", resp).await);
    }
    let json: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| SyncError::Auth(format!("invalid token response JSON: {e}")))?;
    let access_token = json
        .get("access_token")
        .and_then(serde_json::Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| SyncError::Auth("token response missing access_token".to_owned()))?
        .to_owned();
    let refresh_token = json
        .get("refresh_token")
        .and_then(serde_json::Value::as_str)
        .map(str::to_owned);
    let expires_at = json
        .get("expires_in")
        .and_then(serde_json::Value::as_i64)
        .map(|secs| params.now + chrono::Duration::seconds(secs));

    Ok(ProviderCredentials::OAuth2 {
        client_id: params.client_id.to_owned(),
        client_secret: params.client_secret.map(str::to_owned),
        tenant_id: params.tenant_id.map(str::to_owned),
        access_token,
        refresh_token,
        expires_at,
        email: None,
    })
}

async fn format_oauth_error(op: &str, resp: reqwest::Response) -> SyncError {
    let status = resp.status().as_u16();
    let text = resp.text().await.unwrap_or_default();
    let parsed_msg = serde_json::from_str::<serde_json::Value>(&text)
        .ok()
        .and_then(|v| {
            v.get("error_description")
                .and_then(serde_json::Value::as_str)
                .or_else(|| v.get("error").and_then(serde_json::Value::as_str))
                .map(str::to_owned)
        })
        .filter(|s| !s.trim().is_empty());
    let detail: String = parsed_msg
        .unwrap_or_else(|| text.trim().to_owned())
        .chars()
        .take(200)
        .collect();
    if detail.is_empty() {
        SyncError::Auth(format!("{op} failed with HTTP {status}"))
    } else {
        SyncError::Auth(format!("{op} failed with HTTP {status}: {detail}"))
    }
}

/// Refresh an OAuth2 credential using its `refresh_token`.
pub async fn refresh_oauth_token(
    client: &reqwest::Client,
    token_url: &str,
    creds: &ProviderCredentials,
    now: DateTime<Utc>,
) -> Result<ProviderCredentials, SyncError> {
    let ProviderCredentials::OAuth2 {
        client_id,
        client_secret,
        tenant_id,
        refresh_token,
        email,
        ..
    } = creds
    else {
        return Ok(creds.clone());
    };
    let Some(rt) = refresh_token.as_deref().filter(|s| !s.is_empty()) else {
        return Err(SyncError::Auth(
            "no refresh_token available to renew session".to_owned(),
        ));
    };

    let mut form = vec![
        ("client_id", client_id.as_str()),
        ("refresh_token", rt),
        ("grant_type", "refresh_token"),
    ];
    if let Some(secret) = client_secret.as_deref().filter(|s| !s.is_empty()) {
        form.push(("client_secret", secret));
    }
    if tenant_id.is_some() {
        form.push(("scope", "offline_access User.Read Contacts.ReadWrite"));
    }

    let resp = client
        .post(token_url)
        .form(&form)
        .send()
        .await
        .map_err(|e| SyncError::Auth(format!("token refresh failed: {e}")))?;
    if !resp.status().is_success() {
        return Err(format_oauth_error("token refresh", resp).await);
    }
    let json: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| SyncError::Auth(format!("invalid refresh response JSON: {e}")))?;
    let access_token = json
        .get("access_token")
        .and_then(serde_json::Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| SyncError::Auth("refresh response missing access_token".to_owned()))?
        .to_owned();
    let new_refresh = json
        .get("refresh_token")
        .and_then(serde_json::Value::as_str)
        .map(str::to_owned)
        .or_else(|| refresh_token.clone());
    let expires_at = json
        .get("expires_in")
        .and_then(serde_json::Value::as_i64)
        .map(|secs| now + chrono::Duration::seconds(secs));

    Ok(ProviderCredentials::OAuth2 {
        client_id: client_id.clone(),
        client_secret: client_secret.clone(),
        tenant_id: tenant_id.clone(),
        access_token,
        refresh_token: new_refresh,
        expires_at,
        email: email.clone(),
    })
}

/// Best-effort lookup of the signed-in user's email address for Google or Microsoft 365 OAuth tokens.
pub async fn fetch_oauth_email(
    client: &reqwest::Client,
    provider: ProviderKind,
    access_token: &str,
) -> Option<String> {
    let url = match provider {
        ProviderKind::Google => "https://www.googleapis.com/oauth2/v2/userinfo",
        ProviderKind::M365 => "https://graph.microsoft.com/v1.0/me",
        _ => return None,
    };
    let resp = client
        .get(url)
        .bearer_auth(access_token)
        .send()
        .await
        .ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let json: serde_json::Value = resp.json().await.ok()?;
    let raw = match provider {
        ProviderKind::Google => json.get("email").and_then(serde_json::Value::as_str),
        ProviderKind::M365 => json
            .get("mail")
            .and_then(serde_json::Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .or_else(|| {
                json.get("userPrincipalName")
                    .and_then(serde_json::Value::as_str)
            }),
        _ => None,
    }?;
    let trimmed = raw.trim();
    (!trimmed.is_empty()).then(|| trimmed.to_owned())
}
