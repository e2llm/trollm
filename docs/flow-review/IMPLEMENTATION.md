# Flow Review implementation and checks

Flow Review opens a flow package on a desktop so you can inspect its graph,
prompts and tool permissions. To continue after closing the tab, reopen the
same files in the same browser profile and review mode. Load the original and
revised packages in one session to compare them. [Open the viewer](../../apps/flow-review/README.md) · [Interface](INTERFACE.md)

## Implemented scope

- The Rust server uses the plan, registry, bundle-integrity and setup readers.
  It accepts read-only mounted packages, uncompressed tar uploads and source
  files with relative paths. The server removes transient uploads after
  inspection. It rejects unsafe paths, special files and oversized imports.
- Inspection validates the selected entry flow and referenced subflows. Other
  supplied flows remain visible with warnings. Cycles and subflows reached
  from multiple parents are rejected before recursive loading. One parent
  can reference the same subflow more than once.
- The graph and keyboard-accessible node list expose prompts, limits, task
  arguments, tool grants, artifact views, result destinations and recovery.
  The inspector distinguishes authored facts, runtime defaults and values
  that will become known during a run. An `onItemOutcome` edge identifies a
  declared child exit. [Flow reliability](../FLOW-RELIABILITY.md)
- Authored business phases reference actual nodes. Unassigned nodes stay
  visible. Comments keep their source revision, target and excerpt. Changes
  to executable fields and prompt text appear in the comparison view.
  [Check a total presentation](../../flows/starters/check-total/flow-review.json)

The viewer runs separately from Android and the executor. It displays a
package without executing its tools or sending it to a model. Source files
stay with the author. The browser automatically saves review notes on this
device and rebuilds source excerpts when you reopen the files. The comparison
baseline stays in the tab. [Recover or delete notes](../../apps/flow-review/README.md#recover-or-delete-review-notes).

## Validation

| Check | What it exercises |
| --- | --- |
| Rust server tests | Invalid and incomplete inputs, bounded imports, safe paths, presentation references and a generated package with 402 nodes and over 300 KB of source. |
| Browser logic and Chromium fixtures | Graph navigation and viewport behavior, prompts, comments with long excerpts, revision comparisons and a 1,500-node graph. |
| Browser with the Rust HTTP server | Open a mounted starter or an uploaded tar, inspect phases and prompts, download feedback and compare an edited prompt. |
| Podman smoke check on a Linux host | Probe an actual image for readiness, non-root execution, read-only mounts, temporary storage, resource limits, import cleanup and shutdown. |

Run the component checks that cover the change. Use the release notes to
identify which checks were run on a published image. Package validation
establishes structural integrity. Review whether the executable steps and
model instructions support the author's description. [Development commands](../../apps/flow-review/README.md#development-and-checks) · [Check a local image](../../apps/flow-review/deploy/README.md#check-a-local-image) · [Published releases](https://github.com/e2llm/trollm/releases)
