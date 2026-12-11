use super::*;
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::thread::{self, JoinHandle};

const INSTALLATION: &str = "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1";
const MODEL: &str = "fixture/model";
const FINGERPRINT: &str = "served-build";

fn profile(endpoint: &str) -> HostedProfile {
    serde_json::from_value(json!({
        "endpoint": endpoint,
        "model": MODEL,
        "revision": "operator-pinned-revision",
    }))
    .unwrap()
}

fn response() -> Value {
    json!({
        "model": MODEL,
        "system_fingerprint": FINGERPRINT,
        "choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"fixture answer"}}],
        "usage":{"prompt_tokens":9,"completion_tokens":3,"total_tokens":12},
    })
}

fn request(max_tokens: u32) -> GenerateRequest {
    GenerateRequest {
        prompt: "private fixture prompt".into(),
        grammar_gbnf: None,
        max_tokens,
        max_duration: Some(Duration::from_secs(3)),
        stop: Vec::new(),
    }
}

#[test]
fn endpoint_and_profile_pins_bind_the_canonical_url_and_operator_policy() {
    let approved = profile("https://model.example/v1/chat/completions");
    let pin = approved.pin(INSTALLATION).unwrap();
    pin.validate().unwrap();
    let normalized = profile("https://MODEL.EXAMPLE:443/v1/chat/completions");
    assert_eq!(normalized.pin(INSTALLATION).unwrap(), pin);
    for endpoint in [
        "http://localhost/v1/chat/completions",
        "http://model.example/v1/chat/completions",
        "https://model.example:0/v1/chat/completions",
        "https://user:synthetic@model.example/v1/chat/completions",
        "https://model.example/v1/chat/completions?token=synthetic",
        "https://model.example/v1/chat/completions#private",
        "https://model.example/v1/chat/completions/",
        "https://model.example/v1/completions",
    ] {
        assert!(profile(endpoint).pin(INSTALLATION).is_err());
    }
    for endpoint in [
        "http://127.0.0.1:1234/v1/chat/completions",
        "http://[::1]:1234/v1/chat/completions",
    ] {
        assert!(profile(endpoint).pin(INSTALLATION).is_ok());
    }
    assert!(approved.pin("short").is_err());
    let wrong_installation = HostedPin {
        installation_sha256: "short".into(),
        ..pin.clone()
    };
    assert!(HostedModel::new(&approved, &wrong_installation, 32).is_err());
    assert!(HostedModel::new(&approved, &pin, 0).is_err());
    let different_endpoint = profile("https://other.example/v1/chat/completions");
    assert!(HostedModel::new(&different_endpoint, &pin, 32).is_err());
    let mut different_revision = approved.clone();
    different_revision.revision = "other-revision".into();
    assert!(HostedModel::new(&different_revision, &pin, 32).is_err());
    let mut different_fingerprint = approved.clone();
    different_fingerprint.expected_system_fingerprint = Some(FINGERPRINT.into());
    assert!(HostedModel::new(&different_fingerprint, &pin, 32).is_err());
    let mut invalid_timeout = approved.clone();
    invalid_timeout.timeout_seconds = 0;
    assert!(invalid_timeout.pin(INSTALLATION).is_err());
}

#[test]
fn response_fingerprint_must_match_when_pinned_and_is_unverified_when_optional() {
    let diagnostic = |profile: &HostedProfile| {
        let pin = profile.pin(INSTALLATION).unwrap();
        let mut model = HostedModel::new(profile, &pin, 32).unwrap();
        // A zero allowance stays local and gives a blank hosted observation.
        let error = model.generate(request(0)).unwrap_err();
        error
            .downcast_ref::<ModelDiagnosticError>()
            .unwrap()
            .diagnostics
            .hosted
            .clone()
            .unwrap()
    };
    let mut pinned = profile("https://model.example/v1/chat/completions");
    pinned.expected_system_fingerprint = Some(FINGERPRINT.into());
    let pin = pinned.pin(INSTALLATION).unwrap();
    let model = HostedModel::new(&pinned, &pin, 32).unwrap();
    for value in [Value::Null, json!("wrong-fingerprint")] {
        let mut body = response();
        if value.is_null() {
            body.as_object_mut().unwrap().remove("system_fingerprint");
        } else {
            body["system_fingerprint"] = value;
        }
        let mut observed = diagnostic(&pinned);
        let mismatch =
            model.validate_response(serde_json::from_value(body).unwrap(), 8, &mut observed);
        assert_eq!(
            mismatch.err().unwrap().to_string(),
            "hosted model system fingerprint mismatch"
        );
        assert!(observed.verified_returned_model);
        assert!(observed.verified_system_fingerprint.is_none());
        assert!(!observed.provider_reported_usage);
    }
    let mut observed = diagnostic(&pinned);
    assert!(model
        .validate_response(
            serde_json::from_value(response()).unwrap(),
            8,
            &mut observed
        )
        .is_ok());
    assert_eq!(
        observed.verified_system_fingerprint.as_deref(),
        Some(FINGERPRINT)
    );

    let optional = profile("https://model.example/v1/chat/completions");
    let pin = optional.pin(INSTALLATION).unwrap();
    let model = HostedModel::new(&optional, &pin, 32).unwrap();
    let mut observed = diagnostic(&optional);
    assert!(model
        .validate_response(
            serde_json::from_value(response()).unwrap(),
            8,
            &mut observed
        )
        .is_ok());
    assert!(observed.verified_system_fingerprint.is_none());
    assert!(observed.provider_reported_usage);
}

fn endpoint(reply: impl FnOnce(&mut TcpStream) + Send + 'static) -> (String, JoinHandle<Value>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    listener.set_nonblocking(true).unwrap();
    let worker = thread::spawn(move || {
        let accept_start = Instant::now();
        let mut connection = loop {
            match listener.accept() {
                Ok((connection, _)) => break connection,
                Err(error)
                    if error.kind() == std::io::ErrorKind::WouldBlock
                        && accept_start.elapsed() < Duration::from_secs(3) =>
                {
                    thread::sleep(Duration::from_millis(5));
                }
                Err(error) => panic!("fixture did not accept the request: {error}"),
            }
        };
        connection.set_nonblocking(false).unwrap();
        connection
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        connection
            .set_write_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let mut reader = BufReader::new(&mut connection);
        let mut headers = String::new();
        loop {
            let previous = headers.len();
            assert!(reader.read_line(&mut headers).unwrap() > 0);
            if &headers[previous..] == "\r\n" {
                break;
            }
            assert!(headers.len() <= 8192);
        }
        assert!(headers.starts_with("POST /v1/chat/completions HTTP/1.1\r\n"));
        let length = headers
            .lines()
            .find_map(|line| {
                let (name, value) = line.split_once(':')?;
                name.eq_ignore_ascii_case("content-length")
                    .then(|| value.trim().parse::<usize>().unwrap())
            })
            .unwrap();
        assert!(length <= 8192);
        let mut bytes = vec![0; length];
        reader.read_exact(&mut bytes).unwrap();
        let request = serde_json::from_slice(&bytes).unwrap();
        reply(&mut connection);
        request
    });
    (format!("http://{address}/v1/chat/completions"), worker)
}

fn model_with_reply(body: Vec<u8>, context: u32) -> (HostedModel, JoinHandle<Value>) {
    let (endpoint, worker) = endpoint(move |connection| {
        let _ = connection.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n");
        for chunk in body.chunks(8192) {
            if write!(connection, "{:x}\r\n", chunk.len())
                .and_then(|_| connection.write_all(chunk))
                .and_then(|_| connection.write_all(b"\r\n"))
                .is_err()
            {
                return;
            }
        }
        let _ = connection.write_all(b"0\r\n\r\n");
    });
    let settings = profile(&endpoint);
    let pin = settings.pin(INSTALLATION).unwrap();
    (HostedModel::new(&settings, &pin, context).unwrap(), worker)
}

#[test]
fn chunked_http_body_accepts_exact_limit_and_rejects_one_byte_more() {
    for size in [MAX_RESPONSE_BYTES, MAX_RESPONSE_BYTES + 1] {
        let mut bytes = serde_json::to_vec(&response()).unwrap();
        bytes.resize(size, b' ');
        let (mut model, worker) = model_with_reply(bytes, 12);
        let reply = model.generate(request(36));
        let sent = worker.join().unwrap();
        assert_eq!(sent["stream"], false);
        assert_eq!(sent["max_tokens"], 12);
        if size == MAX_RESPONSE_BYTES {
            let result = reply.unwrap();
            assert_eq!(result.finish, FinishReason::Stop);
            assert_eq!(result.text, "fixture answer");
            assert_eq!((result.tokens_in, result.tokens_out), (9, 3));
        } else {
            let error = reply.unwrap_err();
            assert_eq!(
                error.to_string(),
                "hosted model response exceeds its byte limit"
            );
            let measured = error
                .downcast_ref::<ModelDiagnosticError>()
                .unwrap()
                .diagnostics
                .hosted
                .as_ref()
                .unwrap();
            assert!(!measured.provider_reported_usage);
            assert!(measured.request_elapsed_ms.is_some());
        }
    }
}

#[test]
fn usage_accounting_requires_consistent_integers_and_bounds_output_and_context() {
    for usage in [
        Value::Null,
        json!({"prompt_tokens":9.5,"completion_tokens":2,"total_tokens":12}),
        json!({"prompt_tokens":9,"completion_tokens":-1,"total_tokens":8}),
        json!({"prompt_tokens":u32::MAX as u64 + 1,"completion_tokens":1,"total_tokens":1}),
        json!({"prompt_tokens":u32::MAX,"completion_tokens":1,"total_tokens":0}),
        json!({"prompt_tokens":9,"completion_tokens":3,"total_tokens":11}),
        json!({"prompt_tokens":9,"completion_tokens":5,"total_tokens":14}),
    ] {
        let mut reply = response();
        reply["usage"] = usage;
        let (mut model, worker) = model_with_reply(serde_json::to_vec(&reply).unwrap(), 32);
        let error = model.generate(request(4)).unwrap_err();
        let diagnostic = error
            .downcast_ref::<ModelDiagnosticError>()
            .unwrap()
            .diagnostics
            .hosted
            .as_ref()
            .unwrap();
        assert!(!diagnostic.provider_reported_usage);
        assert_eq!(worker.join().unwrap()["max_tokens"], 4);
    }
    let (mut model, worker) = model_with_reply(serde_json::to_vec(&response()).unwrap(), 11);
    let result = model.generate(request(4)).unwrap();
    worker.join().unwrap();
    assert_eq!(result.finish, FinishReason::Length);
    assert!(result.text.is_empty());
    assert_eq!((result.tokens_in, result.tokens_out), (9, 3));
    let diagnostic = result.diagnostics.unwrap().hosted.unwrap();
    assert!(diagnostic.provider_reported_usage);
    assert!(diagnostic.context_limit_exceeded);
}

#[test]
fn deadline_during_partial_body_preserves_unknown_usage() {
    let (endpoint, worker) = endpoint(|connection| {
        connection
            .write_all(
                b"HTTP/1.1 200 OK\r\nContent-Length: 200\r\nConnection: close\r\n\r\n{\"model\":",
            )
            .unwrap();
        thread::sleep(Duration::from_millis(550));
    });
    let settings = profile(&endpoint);
    let pin = settings.pin(INSTALLATION).unwrap();
    let mut model = HostedModel::new(&settings, &pin, 64).unwrap();
    let mut request = request(12);
    request.max_duration = Some(Duration::from_millis(250));
    let error = model.generate(request).unwrap_err();
    assert_eq!(error.to_string(), "hosted model request deadline exceeded");
    let diagnostic = error
        .downcast_ref::<ModelDiagnosticError>()
        .unwrap()
        .diagnostics
        .hosted
        .as_ref()
        .unwrap();
    assert!(!diagnostic.verified_returned_model);
    assert!(!diagnostic.provider_reported_usage);
    assert!(diagnostic.request_elapsed_ms.is_some());
    assert_eq!(worker.join().unwrap()["max_tokens"], 12);
}
