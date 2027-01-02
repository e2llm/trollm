# Proposed extensions to the flow format

Use the current schemas to write a flow today. The plan supplies the graph,
the registry defines tasks and tool permissions, and an optional setup
descriptor gives Android its input fields, model pins and connection
defaults. Format extensions described here are proposals.
[Plan schema](../schemas/execution-plan.v1.schema.json) · [Setup schema](../schemas/flow-setup.v2.schema.json) · [Author a flow](FLOW-AUTHORING.md)

## What an author should be able to describe

A portable authoring interface could bring together the files that describe a
flow’s purpose, inputs, required capabilities, allowed overrides and
user-facing results. A human or a tool should be able to package the same
procedure. A browser recording can supply optional provenance for flows
that use one. A manually authored summary can start with the user’s text.

| Already available | Possible addition |
| --- | --- |
| [trollm-pack](FLOW-AUTHORING.md#package-an-existing-v1-flow) generates an installable v1 manifest and checks the bundle | Extend the authoring kit after agreeing any additional metadata. |
| Task model slots, tool grants, bindings and output contracts | A portable description of required capabilities and operator choices across different hosts. |
| Android setup descriptors and optional Flow Review presentation | Shared catalogue and result-presentation metadata with explicit bindings. |

## Compatibility

A format change needs a schema, version identifier, examples and reader
support. Specify what existing APKs do with the new format and how an
installation identifies changes to its members. Keep credentials in
host settings, separate from the authored bundle.

Preserve the existing execution rules when extending an authoring tool.
The graph controls transitions, the runtime checks model-selected tools
and their arguments, and an uncertain remote write retains its journal and
recovery boundary. Test a small summary, an ambiguous input, a refused tool
and an interrupted write before depending on a new contract.
[Implemented routing](ADAPTIVE-FLOWS.md) · [Flow reliability](FLOW-RELIABILITY.md) · [Runnable examples](../flows/README.md)
