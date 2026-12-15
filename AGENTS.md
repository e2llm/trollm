# Working in trollm

trollm runs authored small-model workflows on Android and Linux. Start with
the [project overview](README.md) and [contribution guide](CONTRIBUTING.md).
To follow an input through a complete example, read [Learn trollm](docs/LEARN-TROLLM.md).

## Work on a flow

A plan (`*.flow.yaml`) declares the graph, transitions and budgets. Its task
registry (`*.tasks.yaml`) declares the instructions, model and tool grants,
bindings, and required outputs for each step. Edit the Markdown prompt named
by the registry to change a model instruction. `input.promptTemplate` is
reserved. Android installs bundles with a manifest of member checksums.
[Anatomy of a flow](docs/ANATOMY-OF-A-FLOW.md) · [Author a flow](docs/FLOW-AUTHORING.md)

- The **coder** writes prose or selects a tool explicitly granted to its task.
  A tool-free **reasoner** can review evidence and advise a later step.
- The **executor** binds the inputs, checks calls and outputs, saves evidence,
  and enforces the authored transitions and limits. A coder can choose an
  allowed exit through `flow.choose`. Reasoner prose stays advisory.
- Use a direct `execution: tool` task for an ordinary call whose arguments
  are fixed or bound. It uses the same checked tool path and mutation journal.
  [Direct tool execution](docs/DIRECT-TOOL-EXECUTION.md)
- Keep task-specific procedure in the flow and exact computation in tools.
  Preserve original tool results when passing a smaller selection of fields
  to the next model. For example, **Check a total** passes the actual sum
  to the comparison task. [Starter sources](flows/starters/check-total/)
- An interrupted write may already have succeeded. Preserve its journal and
  recovery checks. Use a saved tool recording for experiments with revised
  flows. [Replay recorded results](docs/RECORDED-TOOL-REPLAY.md)

## Find the right layer

| Change | Start here |
| --- | --- |
| Shipped starters, prompts and model setup | [Flows](flows/README.md) and [flow prompting](docs/FLOW-PROMPTING.md) |
| Shared validators, templates, personal bundles and browser Wasm | [Portable Rust library](crates/trollm-flow/src/) and [editor guide](docs/FLOW-EDITOR.md) |
| Graph, bindings, artifacts, transitions and recovery | [Core executor](crates/trollm-core/src/) and the [runtime contracts](docs/ARCHITECTURE-ANDROID.md) |
| Tool arguments, built-in operations and MCP policy | [Tool gateway](crates/trollm-mcp/src/) and [built-in tools](docs/BUILTIN-TOOLS.md) |
| Chat templates, model slots and native inference | [Model crate](crates/trollm-models/src/) and [model support](docs/SUPPORTED-MODELS.md) |
| Bundle import, setup and the Kotlin–Rust bridge | [UniFFI bridge](crates/trollm-uniffi/src/) and [Android build guide](apps/android/README.md) |
| Android UI, downloads, permissions or worker lifetime | [Android app](apps/android/app/src/main/) and [Android data](docs/ANDROID-DATA.md) |
| Linux CPU runtime and its local browser UI | [Desktop preview](apps/desktop/README.md) |
| Inspecting a graph or reviewing its prompts | [Flow Review](apps/flow-review/README.md) |
| Schemas and installable examples | [Schemas](schemas/), [source examples](flows/README.md) and [installing on Android](docs/INSTALL-ANDROID.md) |

## Make and check a change

Check the current branch and working tree before editing. Read the affected
schema, reader and nearest tests together. A new bundle field may also need
changes to the installer, templates and existing-input compatibility.
Regenerate bindings and starter bundles with the maintained tools. Preserve
model and bundle checksum checks. Review the scope of any remote tool and
keep credentials, private inputs and unreviewed recordings out of changes.

For a small flow edit, start from the repository root with these checks.

```sh
python3 scripts/validate-examples.py
CARGO_BUILD_JOBS=2 cargo test --locked -p trollm-core --test direct_authoring --no-default-features
```

After editing a packaged starter, run
`python3 scripts/android/make_starter_bundles.py` and then repeat it with
`--check`. Documentation-only changes can use `python3 scripts/check-docs.py`
and a link check. The pinned Rust toolchain and Python requirements live in
[rust-toolchain.toml](rust-toolchain.toml) and [scripts/requirements.txt](scripts/requirements.txt).

Check memory and disk before compiling native code or acquiring models.
Specify the ADB serial for device work. Opening the app should only show the
flow or saved run. Model preparation follows an explicit Start or Resume.
In test reports, identify which parts used scripted models, native weights,
a real device or a connected service.
[Contributor checks](CONTRIBUTING.md#validate-a-change-locally) · [Security reporting](SECURITY.md)
