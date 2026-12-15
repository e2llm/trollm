//! Small, bounded protocol for a single worker or the command-line helper.
//! Input samples are only accepted for preview and cannot travel with an export.
use crate::editor::{catalogue, open, Settings, MAX_EDIT_BYTES};
use anyhow::{ensure, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Deserialize;
use serde_json::{json, Value};

pub const MAX_REQUEST: usize = 4 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "lowercase", deny_unknown_fields)]
enum Request {
    Review {
        sources: crate::review::import::SourceRequest,
    },
    Inspect {
        archive: String,
    },
    Open {
        archive: String,
    },
    Preview {
        settings: Settings,
        sample: String,
    },
    Export {
        archive: String,
        id: String,
        settings: Settings,
    },
}

fn decode(text: &str) -> Result<Vec<u8>> {
    ensure!(
        text.len() <= MAX_EDIT_BYTES.div_ceil(3) * 4,
        "Use Flow Review for packages over 2 MiB."
    );
    Ok(STANDARD.decode(text)?)
}

fn execute(bytes: &[u8]) -> Result<Value> {
    ensure!(bytes.len() <= MAX_REQUEST, "Editor request is too large.");
    Ok(match serde_json::from_slice(bytes)? {
        Request::Review { sources } => json!({"inspection":crate::review::local(sources)?}),
        Request::Inspect { archive } => {
            let files = crate::tar::extract(&decode(&archive)?)?
                .into_iter()
                .map(|entry| {
                    Ok(crate::review::import::SourceFile {
                        path: entry.path,
                        content: String::from_utf8(entry.data)?,
                    })
                })
                .collect::<Result<Vec<_>>>()?;
            json!({"inspection":crate::review::local(crate::review::import::SourceRequest{files,..Default::default()})?})
        }
        Request::Open { archive } => {
            let doc = open(&decode(&archive)?)?;
            json!({"document":doc,"catalogue":catalogue()})
        }
        Request::Preview { settings, sample } => json!({"prompt":settings.preview(&sample)?}),
        Request::Export {
            archive,
            id,
            settings,
        } => {
            let output = open(&decode(&archive)?)?.export(&id, &settings)?;
            json!({"archive":STANDARD.encode(&output),"document":open(&output)?})
        }
    })
}

pub fn dispatch(bytes: &[u8]) -> Vec<u8> {
    let reply = execute(bytes).unwrap_or_else(|error| json!({"error":error.to_string()}));
    reply.to_string().into_bytes()
}

// One synchronous request at a time on a dedicated worker. Never accept
// raw pointers from JS. After each call the worker re-reads memory.buffer
// in case the allocator grew the module's linear memory.
#[cfg(target_arch = "wasm32")]
mod wasm {
    use std::cell::RefCell;

    thread_local! {
        static BUFFER:RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
    }

    #[no_mangle]
    pub extern "C" fn request_buffer(size: usize) -> *mut u8 {
        if size == 0 || size > super::MAX_REQUEST {
            return std::ptr::null_mut();
        }
        BUFFER.with_borrow_mut(|b| {
            b.clear();
            b.resize(size, 0);
            b.as_mut_ptr()
        })
    }
    #[no_mangle]
    pub extern "C" fn process_request() -> usize {
        BUFFER.with_borrow_mut(|b| {
            *b = super::dispatch(b);
            b.len()
        })
    }
    #[no_mangle]
    pub extern "C" fn response_buffer() -> *const u8 {
        BUFFER.with_borrow(|b| b.as_ptr())
    }
}
