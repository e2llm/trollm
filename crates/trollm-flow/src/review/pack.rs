//! Discover v1 inputs from references only. All loading goes through the caller's root.
use super::{import::safe_path, resolve_reference, subflow_references};
use crate::{archive, plan::ExecutionPlan, registry::TaskRegistry, tar};
use anyhow::{ensure, Context, Result};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Read,
    path::Path,
};

/// Pack existing sources without editing their bytes or guessing filenames.
/// The opener receives only normalized package-relative names. It must prevent
/// traversal through links. The caller must verify installation before delivery.
pub fn pack_source<R: Read>(
    entry: &str,
    registry: &str,
    mut open: impl FnMut(&str) -> Result<R>,
) -> Result<Vec<u8>> {
    let mut files = BTreeMap::new();
    let mut remaining = tar::MAX_BUNDLE_BYTES;
    let mut load = |name: &str| -> Result<Vec<u8>> {
        safe_path(name)?;
        ensure!(
            name != archive::MANIFEST_NAME && name.is_ascii() && name.len() <= 100,
            "reserved or non-portable archive name: {name}"
        );
        let mut bytes = Vec::new();
        let limit = tar::MAX_MEMBER_BYTES.min(remaining);
        open(name)
            .with_context(|| format!("opening {name}"))?
            .take(limit + 1)
            .read_to_end(&mut bytes)
            .with_context(|| format!("reading {name}"))?;
        ensure!(
            bytes.len() as u64 <= limit,
            "{name} exceeds the member or archive limit"
        );
        remaining -= bytes.len() as u64;
        Ok(bytes)
    };
    let mut pending = vec![(entry.to_owned(), 0usize)];
    while let Some((name, depth)) = pending.pop() {
        ensure!(depth <= 32, "subflow nesting exceeds 32");
        ensure!(
            name.ends_with(".flow.yaml"),
            "expected <plan-id>.flow.yaml: {name}"
        );
        ensure!(
            !files.contains_key(&name),
            "cycle or duplicate source: {name}"
        );
        ensure!(
            files.len() + 2 < tar::MAX_BUNDLE_ENTRIES,
            "too many bundle files"
        );
        let bytes = load(&name)?;
        let plan = ExecutionPlan::from_yaml_str(yaml(&bytes, &name)?)
            .with_context(|| format!("reading plan {name}"))?;
        if let Some(setup) = plan.setup.as_ref() {
            ensure!(depth == 0, "setup can only be declared by the root flow");
            setup.validate().map_err(anyhow::Error::msg)?;
            ensure!(
                setup.path != name && setup.path != registry,
                "setup path collides with plan or registry"
            );
            let values = load(&setup.path)?;
            ensure!(
                crate::plan::hex_sha256(&values) == setup.sha256,
                "stale setup pin for {}. Review the descriptor and update the root flow explicitly",
                setup.path
            );
            files.insert(setup.path.clone(), values);
        }
        let mut children = BTreeSet::new();
        for child in plan.nodes.values().flat_map(subflow_references) {
            ensure!(
                !child.is_empty() && !child.contains(['/', '\\']) && !matches!(child, "." | ".."),
                "unsafe subflow reference in {name}"
            );
            children.insert(resolve_reference(&name, &format!("{child}.flow.yaml"))?);
            ensure!(
                children.len() + pending.len() + files.len() + 2 < tar::MAX_BUNDLE_ENTRIES,
                "too many bundle files"
            );
        }
        pending.extend(children.into_iter().map(|file| (file, depth + 1)));
        files.insert(name, bytes);
    }
    ensure!(
        !files.contains_key(registry),
        "registry collides with another source"
    );
    let tasks = load(registry)?;
    let parsed = TaskRegistry::from_yaml_str(
        yaml(&tasks, registry)?,
        Path::new(registry).parent().unwrap_or(Path::new("")),
    )
    .with_context(|| format!("reading task registry {registry}"))?;
    files.insert(registry.to_owned(), tasks);
    let mut prompts = BTreeSet::new();
    for path in parsed.tasks.values().filter_map(|t| t.prompt_path()) {
        let path = resolve_reference(registry, path)?;
        ensure!(
            !files.contains_key(&path),
            "prompt path collides with another source: {path}"
        );
        prompts.insert(path);
        ensure!(
            prompts.len() + files.len() < tar::MAX_BUNDLE_ENTRIES,
            "too many bundle files"
        );
    }
    for path in prompts {
        let payload = load(&path)?;
        std::str::from_utf8(&payload).with_context(|| format!("expected UTF-8 prompt {path}"))?;
        files.insert(path, payload);
    }
    let refs = files
        .iter()
        .map(|(name, data)| (name.clone(), data.as_slice()))
        .collect();
    archive::pack(&refs, entry, registry)
}

fn yaml<'a>(data: &'a [u8], name: &str) -> Result<&'a str> {
    // Typed maps can silently overwrite a repeated task or node. Check the
    // YAML mapping first, without reserializing the original source.
    let text = std::str::from_utf8(data).with_context(|| format!("expected UTF-8 YAML {name}"))?;
    serde_yaml::from_str::<serde_yaml::Value>(text)
        .with_context(|| format!("checking YAML keys in {name}"))?;
    Ok(text)
}
