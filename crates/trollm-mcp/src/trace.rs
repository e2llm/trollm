//! Optional measurements of a single synchronous gateway invocation. The scope
//! follows the calling thread through credential, transport and cache adapters.
//! No HTTP content, arguments, paths or credentials cross this boundary.

use crate::ProxyEvent;
use std::cell::RefCell;
use std::rc::Rc;

pub enum Observation {
    Phase {
        track: &'static str,
        label: &'static str,
    },
    Proxy {
        label: &'static str,
        bytes: Option<u64>,
        value: Option<u64>,
    },
}

/// The host returns an opaque token whose destructor timestamps the end.
pub type PhaseScope = Box<dyn std::any::Any>;
type Observer = Rc<dyn Fn(Observation) -> Option<PhaseScope>>;
thread_local! {
    static OBSERVER: RefCell<Option<Observer>> = const { RefCell::new(None) };
}

#[must_use]
pub struct Scope(Option<Observer>);

impl Scope {
    pub fn enter(observer: impl Fn(Observation) -> Option<PhaseScope> + 'static) -> Self {
        Self(OBSERVER.replace(Some(Rc::new(observer))))
    }
}

impl Drop for Scope {
    fn drop(&mut self) {
        OBSERVER.set(self.0.take());
    }
}

fn observe(event: Observation) -> Option<PhaseScope> {
    let observer = OBSERVER.with_borrow(Clone::clone)?;
    observer(event)
}

pub(crate) fn phase(track: &'static str, label: &'static str) -> Option<PhaseScope> {
    observe(Observation::Phase { track, label })
}

pub(crate) fn proxy(event: &ProxyEvent) {
    let (label, bytes, value) = match event {
        ProxyEvent::ResponseSize {
            stage,
            compact_json_utf8_bytes,
            page,
            ..
        } => {
            let label = match stage.as_str() {
                "raw_payload" => "Raw payload",
                "raw_page" => "Raw page",
                "raw_error_payload" => "Error payload",
                "gateway_result" => "Gateway result",
                "failed_result" => "Failed result",
                "complete_collection" => "Complete collection",
                "selected_page" => "Selected page",
                _ => event.kind(),
            };
            (label, *compact_json_utf8_bytes, *page)
        }
        ProxyEvent::FetchProgress { items, .. } => (event.kind(), None, Some(*items)),
        ProxyEvent::FetchComplete { total_items, .. } => (event.kind(), None, Some(*total_items)),
        ProxyEvent::ShapedToFile { bytes, .. } => (event.kind(), Some(*bytes), None),
        ProxyEvent::HttpResponseRefused { status, .. } => {
            (event.kind(), None, Some((*status).into()))
        }
        _ => (event.kind(), None, None),
    };
    drop(observe(Observation::Proxy {
        label,
        bytes,
        value,
    }));
}
