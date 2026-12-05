use anyhow::{ensure, Context, Result};
use std::io::{self, Write};
use std::path::Path;
use trollm_flow_review::tool_requirements;

fn main() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let usage = "usage: cargo run --locked -p trollm-flow-review --example tool_requirements -- <bundle.tar>";
    let path = args.next().context(usage)?;
    ensure!(args.next().is_none(), "{usage}");
    let inventory = tool_requirements::inspect_bundle(Path::new(&path))?;
    let mut stdout = io::stdout().lock();
    serde_json::to_writer_pretty(&mut stdout, &inventory)?;
    writeln!(stdout)?;
    Ok(())
}
