//! Bounded JSON stdin/stdout adapter for scripting the same editor as the SPA.
use std::io::{self, Read, Write};
use trollm_flow::protocol;

fn main() -> io::Result<()> {
    let mut bytes = Vec::new();
    io::stdin()
        .take(protocol::MAX_REQUEST as u64 + 1)
        .read_to_end(&mut bytes)?;
    let result = protocol::dispatch(&bytes);
    let mut out = io::stdout().lock();
    out.write_all(&result)?;
    out.write_all(b"\n")?;
    out.flush()?;
    if result.starts_with(b"{\"error\":") {
        std::process::exit(1)
    }
    Ok(())
}
