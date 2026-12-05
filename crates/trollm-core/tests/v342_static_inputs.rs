//! Pin the real v342 producer's bytes to the fixture used by the journal test.

use std::{collections::BTreeSet, fs};

use serde::Deserialize;
use trollm_core::plan::hex_sha256;

#[path = "../examples/support/v342_static_inputs.rs"]
mod v342;

#[derive(Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd)]
#[serde(rename_all = "camelCase")]
struct Fingerprint {
    sha256: String,
    utf8_bytes: usize,
}

impl Fingerprint {
    fn of(text: &str) -> Self {
        Self {
            sha256: hex_sha256(text.as_bytes()),
            utf8_bytes: text.len(),
        }
    }
}

#[derive(Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd)]
struct Pair {
    prompt: Fingerprint,
    grammar: Option<Fingerprint>,
    tool: Option<String>,
}

#[test]
fn published_model_inputs_match_the_journal_pair_fixture() {
    let published_files = include_str!("../../../examples/run-342/SHA256SUMS");
    let bundle = format!("{}  amazon-cart-v342.tar", v342::BUNDLE_SHA256);
    assert!(published_files.lines().any(|entry| entry == bundle));
    let fixture: Vec<Pair> =
        serde_json::from_str(include_str!("fixtures/v342_static_inputs.json")).unwrap();
    let expected: BTreeSet<_> = fixture.into_iter().collect();
    assert_eq!(expected.len(), 18);
    let actual: BTreeSet<_> = v342::candidates()
        .unwrap()
        .into_iter()
        .map(|(request, tool)| Pair {
            prompt: Fingerprint::of(&request.prompt),
            grammar: request.grammar.as_deref().map(Fingerprint::of),
            tool,
        })
        .collect();
    assert_eq!(actual, expected);
}

#[test]
fn published_inputs_reader_accepts_only_bounded_regular_files() {
    let temp = std::env::temp_dir().join(format!("trollm-v342-reader-{}", uuid::Uuid::new_v4()));
    fs::create_dir(&temp).unwrap();
    let path = temp.join("data");
    fs::write(&path, b"v342 test").unwrap();
    assert_eq!(v342::read_bounded(&path).unwrap(), b"v342 test");
    assert!(v342::read_bounded(&temp).is_err());

    #[cfg(unix)]
    {
        let link = temp.join("link");
        std::os::unix::fs::symlink(&path, &link).unwrap();
        assert!(v342::read_bounded(&link).is_err());
        fs::remove_file(link).unwrap();
    }

    fs::OpenOptions::new()
        .write(true)
        .open(&path)
        .unwrap()
        .set_len(1024 * 1024 + 1)
        .unwrap();
    assert!(v342::read_bounded(&path).is_err());
    fs::remove_file(path).unwrap();
    fs::remove_dir(temp).unwrap();
}
