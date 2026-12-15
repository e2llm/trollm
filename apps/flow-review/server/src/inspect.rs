use crate::import::SourceRequest;
use anyhow::Result;

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::{collections::BTreeSet, fs, path::Path};
use trollm_core::{ExecutionPlan, TaskRegistry};
pub use trollm_flow::review::{Candidates, Diagnostic, Inspection};

pub fn inspect(request: SourceRequest, temp_root: &Path, display_name: &str) -> Result<Inspection> {
    inspect_validated(request, temp_root, display_name, |_, _| {})
}

/// Project typed plans only after the existing package and authoring checks.
pub(crate) fn inspect_validated(
    request: SourceRequest,
    temp_root: &Path,
    display_name: &str,
    mut on_validated: impl FnMut(&ExecutionPlan, &TaskRegistry),
) -> Result<Inspection> {
    // A private directory is owned by this call; Drop cleans every success/error.
    fs::create_dir_all(temp_root)?;
    let mut builder = tempfile::Builder::new();
    builder.prefix("inspection-");
    #[cfg(unix)]
    builder.permissions(fs::Permissions::from_mode(0o700));
    let stage = builder.tempdir_in(temp_root)?;
    trollm_flow::review::project(
        request,
        display_name,
        |files, check_manifest, loaded_paths| {
            let validation = (|| {
                for (path, content) in files {
                    let target = stage.path().join(path);
                    fs::create_dir_all(target.parent().unwrap())?;
                    fs::write(target, content)?;
                }
                let (plan, registry, setup) = trollm_uniffi::bundle::inspect_materialized_bundle(
                    stage.path(),
                    check_manifest,
                )?;
                fn collect_loaded(plan: &ExecutionPlan, base: &Path, paths: &mut BTreeSet<String>) {
                    if let Some(path) = plan
                        .source_path
                        .as_ref()
                        .and_then(|path| path.strip_prefix(base).ok())
                    {
                        paths.insert(path.to_string_lossy().into_owned());
                    }
                    for child in plan.subflows.values() {
                        collect_loaded(child, base, paths);
                    }
                }
                collect_loaded(&plan, &stage.path().canonicalize()?, loaded_paths);
                trollm_core::validate::validate_authoring_provenance(&plan, &registry)?;
                trollm_core::validate::validate_plan(&plan)?;
                trollm_core::validate::validate_with_registry(&plan, &registry)?;
                let setup = setup.map(serde_json::to_value).transpose()?;
                on_validated(&plan, &registry);
                Ok(setup)
            })();
            validation.map_err(|error: anyhow::Error| {
                let mut message = format!("{error:#}");
                if let Ok(root) = stage.path().canonicalize() {
                    message = message.replace(root.to_string_lossy().as_ref(), "<package>");
                }
                anyhow::anyhow!(
                    message.replace(stage.path().to_string_lossy().as_ref(), "<package>")
                )
            })
        },
    )
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use crate::import::{self, SourceFile};

    #[test]
    fn bundle_contents_are_private_while_staged() {
        let archive = include_bytes!("../../../android/app/src/main/assets/flows/check-total.tar");
        let files = import::archive(archive)
            .unwrap()
            .into_iter()
            .map(|(path, content)| SourceFile { path, content })
            .collect();
        let root = tempfile::tempdir().unwrap();
        let mut checked = false;
        let result = inspect_validated(
            SourceRequest {
                files,
                ..Default::default()
            },
            root.path(),
            "",
            |plan, _| {
                let path = plan.source_path.as_ref().unwrap();
                assert!(path.is_file());
                let stage = path.parent().unwrap();
                assert_eq!(
                    stage.parent(),
                    Some(root.path().canonicalize().unwrap().as_path())
                );
                assert_eq!(
                    fs::metadata(stage).unwrap().permissions().mode() & 0o777,
                    0o700
                );
                checked = true;
            },
        )
        .unwrap();
        assert!(result.valid && checked);
        assert_eq!(fs::read_dir(root.path()).unwrap().count(), 0);
    }
}
