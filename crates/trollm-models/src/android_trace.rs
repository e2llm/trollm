//! Native diagnostic slices for model operations.

#[derive(Clone, Copy)]
pub enum Phase {
    Verify,
    Load,
    Prepare,
    Prefill,
    Decode,
}

/// A single verify/load or generation operation on its executing thread.
/// No ID is allocated unless a phase starts with both worker consent and
/// system tracing enabled. The guard ends the section on errors and unwind.
pub struct Operation {
    #[cfg(all(target_os = "android", feature = "android-trace"))]
    consent: bool,
    #[cfg(all(target_os = "android", feature = "android-trace"))]
    id: Option<String>,
    #[cfg(all(target_os = "android", feature = "android-trace"))]
    section: Option<Section>,
}

impl Operation {
    pub fn new(_consent: bool) -> Self {
        Self {
            #[cfg(all(target_os = "android", feature = "android-trace"))]
            consent: _consent,
            #[cfg(all(target_os = "android", feature = "android-trace"))]
            id: None,
            #[cfg(all(target_os = "android", feature = "android-trace"))]
            section: None,
        }
    }

    pub fn begin(&mut self, _phase: Phase) {
        self.end();
        #[cfg(all(target_os = "android", feature = "android-trace"))]
        {
            if !self.consent || !unsafe { ATrace_isEnabled() } {
                return;
            }
            let phase = match _phase {
                Phase::Verify => "verify",
                Phase::Load => "load",
                Phase::Prepare => "prepare",
                Phase::Prefill => "prefill",
                Phase::Decode => "decode",
            };
            if self.id.is_none() {
                let mut bytes = [0; 16];
                if getrandom::fill(&mut bytes).is_err() {
                    return;
                }
                self.id = Some(format!("{:032x}", u128::from_ne_bytes(bytes)));
            }
            let id = self.id.as_deref().unwrap();
            let name = std::ffi::CString::new(format!("trollm/{id}/{phase}")).unwrap();
            // The section name is consumed during this call. It contains only
            // the fixed prefix and phase name and an operation-local random ID.
            unsafe { ATrace_beginSection(name.as_ptr()) };
            self.section = Some(Section(std::marker::PhantomData));
        }
    }

    pub fn end(&mut self) {
        #[cfg(all(target_os = "android", feature = "android-trace"))]
        drop(self.section.take());
    }

    pub fn id(&self) -> Option<&str> {
        #[cfg(all(target_os = "android", feature = "android-trace"))]
        return self.id.as_deref();
        #[cfg(not(all(target_os = "android", feature = "android-trace")))]
        None
    }
}

// ATrace sections must end on the same thread that began them.
#[cfg(all(target_os = "android", feature = "android-trace"))]
struct Section(std::marker::PhantomData<*const ()>);

#[cfg(all(target_os = "android", feature = "android-trace"))]
impl Drop for Section {
    fn drop(&mut self) {
        unsafe { ATrace_endSection() };
    }
}

#[cfg(all(target_os = "android", feature = "android-trace"))]
#[link(name = "android")]
unsafe extern "C" {
    fn ATrace_isEnabled() -> bool;
    fn ATrace_beginSection(name: *const std::ffi::c_char);
    fn ATrace_endSection();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_consent_never_allocates_an_id() {
        let mut trace = Operation::new(false);
        trace.begin(Phase::Verify);
        trace.begin(Phase::Load);
        trace.end();
        assert_eq!(trace.id(), None);
    }

    #[cfg(not(all(target_os = "android", feature = "android-trace")))]
    #[test]
    fn other_builds_never_allocate_an_id() {
        let mut trace = Operation::new(true);
        trace.begin(Phase::Prepare);
        trace.begin(Phase::Prefill);
        trace.begin(Phase::Decode);
        trace.end();
        assert_eq!(trace.id(), None);
    }
}
