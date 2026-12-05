//! Reconstruct candidate request text for the two published v342 journals.
//! Verify the candidates against the respective journal with run_evidence.py.

use std::{
    collections::BTreeMap,
    env,
    fs::{self, DirBuilder, OpenOptions},
    io::{self, Write as _},
    path::Path,
};

use trollm_core::plan::hex_sha256;

#[path = "support/v342_static_inputs.rs"]
mod v342;

fn write_inputs(directory: &Path, inputs: &BTreeMap<String, String>) -> io::Result<()> {
    let mut builder = DirBuilder::new();
    let mut file = OpenOptions::new();
    file.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::{DirBuilderExt as _, OpenOptionsExt as _};
        builder.mode(0o700);
        file.mode(0o600);
    }
    builder.create(directory)?;
    let mut created = Vec::new();
    let result: io::Result<()> = (|| {
        for (sha, text) in inputs {
            let path = directory.join(sha);
            let mut stream = file.open(&path)?;
            created.push(path);
            stream.write_all(text.as_bytes())?;
        }
        Ok(())
    })();
    if result.is_err() {
        // The directory was created exclusively by this invocation. Remove
        // only files it opened, including an incomplete write.
        for path in created {
            let _ = fs::remove_file(path);
        }
        let _ = fs::remove_dir(directory);
    }
    result
}

fn main() -> std::process::ExitCode {
    let mut arguments = env::args_os().skip(1);
    let Some(directory) = arguments.next().filter(|_| arguments.next().is_none()) else {
        eprintln!("Usage: v342_static_inputs NEW_OUTPUT_DIRECTORY");
        return std::process::ExitCode::FAILURE;
    };
    let Ok(candidates) = v342::candidates() else {
        eprintln!("Could not verify or read the checked-in v342 flow.");
        return std::process::ExitCode::FAILURE;
    };
    let inputs = candidates
        .into_keys()
        .flat_map(|request| std::iter::once(request.prompt).chain(request.grammar))
        .map(|text| (hex_sha256(text.as_bytes()), text))
        .collect();
    if write_inputs(Path::new(&directory), &inputs).is_err() {
        eprintln!("Could not write candidate inputs to a new output directory.");
        return std::process::ExitCode::FAILURE;
    }
    println!("Wrote {} v342 candidate content files.", inputs.len());
    std::process::ExitCode::SUCCESS
}
