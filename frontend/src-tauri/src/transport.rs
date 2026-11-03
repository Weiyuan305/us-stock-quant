use std::{collections::BTreeMap, time::Duration};

use futures_util::StreamExt;
use reqwest::{Client, Method, redirect::Policy};
use secrecy::ExposeSecret;
use serde::Serialize;
use tauri::{AppHandle, Emitter};
use tokio_tungstenite::{connect_async, tungstenite};

use crate::sidecar::SessionMaterial;

const MAX_REQUEST_BODY: usize = 1_048_576;
const MAX_RESPONSE_BODY: usize = 8_388_608;
const MAX_STREAM_MESSAGE: usize = 1_048_576;

#[derive(Clone, Debug, Serialize)]
pub struct ApiResponse {
    pub status: u16,
    pub headers: BTreeMap<String, String>,
    pub body: String,
}

pub struct ApiRequest {
    method: Method,
    path: String,
    body: Option<String>,
}

impl ApiRequest {
    pub fn parse(method: &str, path: String, body: Option<String>) -> Result<Self, &'static str> {
        let method = match method {
            "GET" => Method::GET,
            "POST" => Method::POST,
            "PUT" => Method::PUT,
            "DELETE" => Method::DELETE,
            _ => return Err("desktop_invalid_api_method"),
        };
        if !path.starts_with("/api/v1/")
            || path.len() > 2048
            || path.contains("://")
            || path.split(['/', '?', '&']).any(|item| item == "..")
        {
            return Err("desktop_invalid_api_path");
        }
        if path
            .split_once('?')
            .map(|(_, query)| {
                query.split('&').any(|entry| {
                    entry
                        .split_once('=')
                        .is_some_and(|(key, value)| key == "mode" && value == "demo")
                })
            })
            .unwrap_or(false)
        {
            return Err("desktop_live_only");
        }
        if body
            .as_ref()
            .is_some_and(|value| value.len() > MAX_REQUEST_BODY)
        {
            return Err("desktop_api_body_too_large");
        }
        if body.as_ref().is_some_and(|value| {
            serde_json::from_str::<serde_json::Value>(value)
                .is_ok_and(|payload| requests_demo(&payload))
        }) {
            return Err("desktop_live_only");
        }
        if matches!(method, Method::GET | Method::DELETE) && body.is_some() {
            return Err("desktop_invalid_api_body");
        }
        Ok(Self { method, path, body })
    }
}

fn requests_demo(value: &serde_json::Value) -> bool {
    match value {
        serde_json::Value::Object(items) => items.iter().any(|(key, item)| {
            (key == "mode"
                && item
                    .as_str()
                    .is_some_and(|mode| mode.eq_ignore_ascii_case("demo")))
                || (key == "providers"
                    && item.as_array().is_some_and(|providers| {
                        providers.iter().any(|provider| {
                            provider
                                .as_str()
                                .is_some_and(|name| name.eq_ignore_ascii_case("demo"))
                        })
                    }))
                || requests_demo(item)
        }),
        serde_json::Value::Array(items) => items.iter().any(requests_demo),
        _ => false,
    }
}

pub async fn send_api_request(
    session: SessionMaterial,
    request: ApiRequest,
) -> Result<ApiResponse, &'static str> {
    let client = Client::builder()
        .redirect(Policy::none())
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(60))
        .build()
        .map_err(|_| "desktop_api_request_failed")?;
    let mut builder = client
        .request(
            request.method,
            format!("{}{}", session.base_url, request.path),
        )
        .header("X-Northstar-Session", session.token.expose_secret())
        .header("Content-Type", "application/json");
    if let Some(body) = request.body {
        builder = builder.body(body);
    }
    let response = builder
        .send()
        .await
        .map_err(|_| "desktop_api_request_failed")?;
    if response
        .content_length()
        .is_some_and(|length| length > MAX_RESPONSE_BODY as u64)
    {
        return Err("desktop_api_response_too_large");
    }
    let status = response.status().as_u16();
    let content_type = response
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .unwrap_or("application/json")
        .to_owned();
    let bytes = response
        .bytes()
        .await
        .map_err(|_| "desktop_api_request_failed")?;
    if bytes.len() > MAX_RESPONSE_BODY {
        return Err("desktop_api_response_too_large");
    }
    let body = String::from_utf8(bytes.to_vec()).map_err(|_| "desktop_api_response_invalid")?;
    Ok(ApiResponse {
        status,
        headers: BTreeMap::from([("content-type".to_owned(), content_type)]),
        body,
    })
}

pub async fn forward_quote_stream(app: AppHandle, session: SessionMaterial) {
    let url = format!("{}/api/v1/quotes/stream", session.websocket_base_url);
    let request = match tungstenite::http::Request::builder()
        .uri(url)
        .header(
            "Sec-WebSocket-Protocol",
            format!(
                "northstar.v1, northstar.session.{}",
                session.token.expose_secret()
            ),
        )
        .body(())
    {
        Ok(request) => request,
        Err(_) => return,
    };
    let Ok((mut stream, _)) = connect_async(request).await else {
        return;
    };
    while let Some(message) = stream.next().await {
        let Ok(message) = message else { break };
        let tungstenite::Message::Text(text) = message else {
            continue;
        };
        if text.len() > MAX_STREAM_MESSAGE {
            break;
        }
        let Ok(payload) = serde_json::from_str::<serde_json::Value>(text.as_str()) else {
            continue;
        };
        let valid = payload
            .as_object()
            .and_then(|item| item.get("type"))
            .and_then(serde_json::Value::as_str)
            .is_some_and(|event| {
                matches!(
                    event,
                    "snapshot" | "quote" | "provider_status" | "alert" | "heartbeat"
                )
            });
        if valid {
            let _ = app.emit("northstar://quote", payload);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::ApiRequest;

    #[test]
    fn api_request_accepts_only_relative_live_api_paths() {
        assert!(ApiRequest::parse("GET", "/api/v1/health".to_owned(), None).is_ok());
        assert!(
            ApiRequest::parse(
                "GET",
                "/api/v1/screenings/latest?mode=demo".to_owned(),
                None,
            )
            .is_err()
        );
        assert!(ApiRequest::parse("GET", "https://example.com".to_owned(), None).is_err());
        assert!(ApiRequest::parse("GET", "/api/v1/../private".to_owned(), None).is_err());
        assert!(matches!(
            ApiRequest::parse(
                "POST",
                "/api/v1/data/refresh".to_owned(),
                Some(r#"{"mode":"demo"}"#.to_owned()),
            ),
            Err("desktop_live_only")
        ));
    }
}
