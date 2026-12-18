//! A bounded pull interface shared by Android document exports and desktop HTTP.
//! Files are opened under the resume lock. Slow readers never hold that lock.
use crate::{hardware_timeline, history, perfetto, TrollmError, TrollmRuntime};
use std::io::{self, BufWriter, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::Duration;

const CHUNK: usize = 64 * 1024;

enum Message {
    Data(Vec<u8>),
    Done,
    Error,
}

struct Output(mpsc::SyncSender<Message>);

impl Write for Output {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        let n = bytes.len().min(CHUNK);
        if n != 0 {
            self.0
                .send(Message::Data(bytes[..n].to_vec()))
                .map_err(|_| io::ErrorKind::BrokenPipe)?;
        }
        Ok(n)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[derive(uniffi::Object)]
pub struct PerfettoExport {
    input: Mutex<Option<mpsc::Receiver<Message>>>,
    cancelled: AtomicBool,
}

impl PerfettoExport {
    pub(crate) fn stream(
        write: impl FnOnce(&mut dyn Write) -> anyhow::Result<()> + Send + 'static,
    ) -> Result<Arc<Self>, TrollmError> {
        let (send, recv) = mpsc::sync_channel(2);
        std::thread::Builder::new()
            .name("trollm-export".into())
            .spawn(move || {
                let mut stream = BufWriter::with_capacity(CHUNK, Output(send.clone()));
                let result = write(&mut stream).and_then(|()| Ok(stream.flush()?));
                // Discard any buffered tail after an error before publishing status.
                let _ = stream.into_parts();
                // Never mistake an error or a panic for a successful, shorter file.
                let _ = send.send(if result.is_ok() {
                    Message::Done
                } else {
                    Message::Error
                });
            })
            .map_err(|_| TrollmError::Run("cannot start trace export".into()))?;
        Ok(Arc::new(Self {
            input: Mutex::new(Some(recv)),
            cancelled: AtomicBool::new(false),
        }))
    }
}

#[uniffi::export]
impl PerfettoExport {
    /// Revoke a one-use stream without waiting on a blocked producer or reader.
    /// A cancelled stream always reports failure, never a successful short file.
    pub fn cancel(&self) {
        self.cancelled.store(true, Ordering::Release);
        if let Ok(mut input) = self.input.try_lock() {
            *input = None;
        }
    }

    pub fn next_chunk(&self) -> Result<Vec<u8>, TrollmError> {
        let mut input = self.input.lock().unwrap();
        let result = loop {
            if self.cancelled.load(Ordering::Acquire) {
                *input = None;
                return Err(TrollmError::Run("trace transfer cancelled".into()));
            }
            let Some(receiver) = input.as_ref() else {
                return Ok(Vec::new());
            };
            let result = receiver.recv_timeout(Duration::from_millis(50));
            if !matches!(result, Err(mpsc::RecvTimeoutError::Timeout))
                && !self.cancelled.load(Ordering::Acquire)
            {
                break result;
            }
        };
        match result {
            Ok(Message::Data(data)) => Ok(data),
            Ok(Message::Done) => {
                *input = None;
                Ok(Vec::new())
            }
            _ => Err(TrollmError::Run("incomplete trace export".into())),
        }
    }
}

#[uniffi::export]
impl TrollmRuntime {
    pub fn run_perfetto_info(&self, run_id: String) -> Result<String, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _lock = self.resume_lock.lock().unwrap();
        hardware_timeline::info(
            &self.base.join("runs").join(&run_id),
            self.run_worker_active(&run_id),
        )
        .map_err(|_| TrollmError::Run("cannot read trace coverage".into()))
    }

    pub fn run_timeline_summary(&self, run_id: String) -> Result<String, TrollmError> {
        let workers = self.inactive_trace(&run_id, hardware_timeline::workers)?;
        perfetto::compact(workers).map_err(|_| TrollmError::Run("timeline unavailable".into()))
    }

    pub fn open_run_perfetto(&self, run_id: String) -> Result<Arc<PerfettoExport>, TrollmError> {
        let workers = self.inactive_trace(&run_id, hardware_timeline::workers)?;
        PerfettoExport::stream(move |out| perfetto::export(workers, out))
    }

    pub fn open_run_hardware_timeline(
        &self,
        run_id: String,
        worker_id: String,
    ) -> Result<Arc<PerfettoExport>, TrollmError> {
        let worker =
            self.inactive_trace(&run_id, |path| hardware_timeline::source(path, &worker_id))?;
        PerfettoExport::stream(move |out| {
            for line in worker.lines {
                writeln!(out, "{}", line?)?;
            }
            Ok(())
        })
    }

    pub fn delete_run_perfetto(&self, run_id: String) -> Result<(), TrollmError> {
        self.inactive_trace(&run_id, hardware_timeline::delete)
    }
}

impl TrollmRuntime {
    fn inactive_trace<T>(
        &self,
        id: &str,
        read: impl FnOnce(&std::path::Path) -> io::Result<T>,
    ) -> Result<T, TrollmError> {
        history::validate_run_id(id)?;
        let _lock = self.resume_lock.lock().unwrap();
        if self.run_worker_active(id) {
            return Err(TrollmError::Run("trace worker still active".into()));
        }
        read(&self.base.join("runs").join(id))
            .map_err(|_| TrollmError::Run("trace unavailable".into()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancel_unblocks_a_waiting_reader_and_rejects_further_reads() {
        let (release, stalled) = mpsc::channel::<()>();
        let export = PerfettoExport::stream(move |writer| {
            let _ = stalled.recv();
            writer.write_all(b"delayed")?;
            Ok(())
        })
        .unwrap();
        let reader = export.clone();
        let (sent, result) = mpsc::channel();
        let handle = std::thread::spawn(move || sent.send(reader.next_chunk().is_err()).unwrap());
        let deadline = std::time::Instant::now() + Duration::from_secs(3);
        while export.input.try_lock().is_ok() {
            assert!(std::time::Instant::now() < deadline);
            std::thread::yield_now();
        }
        export.cancel();
        assert!(result.recv_timeout(Duration::from_secs(2)).unwrap());
        export.cancel();
        assert!(export.next_chunk().is_err());
        drop(release);
        handle.join().unwrap();
    }

    #[test]
    fn cancel_releases_backpressure_even_without_another_pull() {
        let (done, result) = mpsc::channel();
        let export = PerfettoExport::stream(move |writer| {
            let failed = writer.write_all(&vec![3; 10 * CHUNK]).is_err();
            done.send(failed)?;
            Ok(())
        })
        .unwrap();
        assert_eq!(export.next_chunk().unwrap().len(), CHUNK);
        export.cancel();
        assert!(result.recv_timeout(Duration::from_secs(2)).unwrap());
        assert!(export.next_chunk().is_err());
    }

    #[test]
    fn streaming_keeps_partial_write_failures_distinct_from_eof() {
        let export = PerfettoExport::stream(|out| {
            out.write_all(&vec![1; CHUNK + 3])?;
            out.write_all(&[4, 5, 6])?;
            anyhow::bail!("fixture interrupted")
        })
        .unwrap();
        assert_eq!(export.next_chunk().unwrap().len(), CHUNK);
        assert_eq!(export.next_chunk().unwrap(), vec![1; 3]);
        assert!(export.next_chunk().is_err());
        assert!(export.next_chunk().is_err());
    }
}
