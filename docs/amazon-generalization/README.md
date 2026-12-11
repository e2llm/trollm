# Generalizing the Amazon demonstrator

The Amazon demonstrator shows how one flow can process a list of requests
while retaining the evidence for each item. The same runtime supports other
procedures, such as ticket triage, through authored steps and tools. For a
package you can import and two actual phone runs, use the v342 example.
Its archive records the flow, models and APK used for each run. [v342 bundle and phone runs](../../examples/run-342/README.md)

## Target

The flow takes a prepared list of one to eight distinct products, requested
quantities and a budget. The same package handles different item counts and
orders. The eight-item limit bounds the work. Its device time depends on the
executed steps, model and inputs. [Child-return sizes and scripted measurements](G2-CONTRACT.md#scripted-composition-measurement)

```mermaid
flowchart LR
    A[Prepared request] --> B[Materialize bounded worklist]
    B --> C[Observe baseline cart]
    C --> D[Discover and assess each item]
    D --> E[Check complete basket and budget]
    E --> F[For each item: fresh facts, Add if needed, observe]
    F --> G[One final cart observation]
    G --> H[Verify each requested line]
    H --> I[Exact total and final assessment]
    I --> J[Report]
    D --> U[Stop unresolved]
    E --> U
    F --> U
    H --> U
    I --> U
```

The three iterations are ordinary `foreach` passes. Per-item model tasks receive
the same stable instructions and the current original request. The root handles
cross-item concerns. No model-generated JSON worklist, prose routing words,
expression language, Amazon executor branch or automatically repeated Add is
introduced.

## Why generalization may help

Giving a child the original request for its current item removes a repeated
choice between products. For example, a shortened search phrase might omit a
size constraint. The child still receives the original size when deciding
whether an offer qualifies. An edit to that child applies to every item.

Shared YAML can still lead to many model calls. Compare the number of calls,
input tokens, model phases and tool work before drawing a timing conclusion.
Fresh observations also take time and let the flow check what actually changed.

## Reading order

1. The [procedure and capability contracts](DESIGN.md) explain how each child gets its inputs, handles uncertainty and returns evidence.
2. The [measurement contracts](PERFORMANCE.md) define timing and size fields and show how to interpret host observations.
3. The [implementation and checks](IMPLEMENTATION.md) link the generic contracts to their tests and resource limits.

For the current Android download and release checks, open the release notes
for the version you want to use. [Android installation](../INSTALL-ANDROID.md)
