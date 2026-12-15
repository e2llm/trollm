# Flow Review companion

The [2.3.0 editor](../FLOW-EDITOR.md) adds constrained personal copies and
local, browser-based inspection to this companion. The earlier design and
the server API below describe the full self-hosted review workflow.

Open a source folder or bundle in Flow Review to see which steps the runtime
can take, what each model receives and which tools it may call. You can attach
comments to a particular revision, export feedback and compare two packages on
the same desktop. [Start Flow Review](../../apps/flow-review/deploy/README.md#start-the-viewer-with-docker)

- [Design](DESIGN.md) describes graph navigation, package import and temporary storage.
- [Interface](INTERFACE.md) documents the versioned HTTP API, authored presentation and feedback format.
- [Implementation and checks](IMPLEMENTATION.md) connects these behaviors to the Rust server, browser and container tests.

The [application](../../apps/flow-review/README.md) has its own Rust server and
browser interface. The flow's plan and task registry define its execution.
