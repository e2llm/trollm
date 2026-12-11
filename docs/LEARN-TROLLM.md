# Follow a flow from two prices to an answer

Open **Check a total** in the Android flow library. Enter **Two items cost
39.99 and 40.10** and put **80** in the separate budget field. That gives you
an answer you can check by hand. The items cost **80.09**, nine cents over
budget. Download the models shown on the setup screen and tap **Start run**.
If you'd prefer a smaller first download, start with **Summarize text** and
follow the calculator example here. [Install and run a starter](INSTALL-ANDROID.md#first-run)

## Follow the data through the actual starter

The same **flow** can handle another pair of prices. Each time you start it,
trollm creates a **run** with that input, its own progress and its own result.
Open the plan to see the route the four tasks take.
[Check a total plan](../flows/starters/check-total/check-total.flow.yaml)

```text
sum → compare → advise → report → done
```

| Step | What happens with these inputs |
| --- | --- |
| **sum** | The first model reads your sentence, picks `39.99` and `40.10`, and asks the phone's calculator to add them. For those operands the calculator returns `80.09`. |
| **compare** | The runtime passes the saved `80.09` and your budget of `80` straight to the calculator. Its comparison returns `greater`. This step costs no model call. |
| **advise** | A second model reads the original sentence and both calculator results, then writes a short assessment. |
| **report** | The first model receives the same evidence plus the assessment and writes the answer you see. |

Those numbers are the expected result for this example. When you try it, compare
the final wording with the two prices you entered. If the arithmetic looks odd,
the most revealing question is often **which two numbers did the model pass to
the calculator?** A calculator will happily add a budget that was accidentally
selected as an item price.

## Three roles cooperate

trollm calls the model that chooses a tool the **coder**. Here it chooses
two operands. In the last step the same role writes prose. A flow author
gives each task the tools it needs. The final report task gets none.

The **reasoner** gives a second opinion in plain text. It receives the
original input and results so it can spot a questionable selection. A
summary flow can skip this role entirely.

The **runtime** runs the steps, checks the shape of each tool result and
saves it. A saved calculator response is an **artifact**. Passing one exact
value from it to the next step is a **binding**. You can see this in
`compare-budget`. Its `left` argument comes from `sum.outputs.calculation.result`,
`right` comes from the budget field, and the operation is fixed to
`compare`. [Task registry](../flows/starters/check-total/check-total.tasks.yaml) · [Direct tool execution](DIRECT-TOOL-EXECUTION.md)

## Try a change

Give the flow two new prices and predict the answer before you run it. To
compare a changed prompt on the *same* observations, enable **Save tool
calls and results** on a fresh 2.1 run. On a workstation, exact replay
can give the revised flow its original calculator responses. If it asks for
different numbers, replay stops at that call and shows the difference.
[Record and replay a flow](RECORDED-TOOL-REPLAY.md)

Try leaving a price out as a separate experiment. This starter expects two
item amounts and its first task requires a calculator result. A missing call
fails that step. A plausible choice of the wrong operands can still pass.
If a real task needs a “please clarify” outcome, add it to the graph and let
the coder select an allowed exit with `flow.choose`. The runtime checks that
choice. [Example with alternative routes](ADAPTIVE-FLOWS.md)

## What the files contribute

| To change… | Open… |
| --- | --- |
| Which step comes next or how long the run may take | [The plan](../flows/starters/check-total/check-total.flow.yaml) |
| Who does a task, what tools it can use and what result it must produce | [The task registry](../flows/starters/check-total/check-total.tasks.yaml) |
| What the model is asked to do | [The prompt files](../flows/starters/check-total/prompts/) named in the registry |
| The input fields, default models and connection settings shown on Android | [The setup file](../flows/starters/check-total/setup.json) |

For a first edit, change a registry-linked prompt and rebuild the bundle.
The `.tar` contains the plan, registry, prompts and a manifest of their
checksums. Import the rebuilt bundle from **Manage flows**. The plan’s
`input.promptTemplate` field is reserved, so put changes to the wording in
the prompt file. [Edit and package a starter prompt](FLOW-AUTHORING.md#make-one-small-change-to-an-existing-starter)

## What stays on the device, and what can be elsewhere

Once the two model files are ready, **Check a total** runs locally. Opening
the library leaves the models on disk. **Start run** or **Resume saved run**
begins preparation. The Android app owns the foreground worker and saved
history, and the Rust executor runs the graph. [How models are prepared](MODEL-PREPARATION.md)

For a different kind of task, **Browse and summarize** can use E2LLM to read a
page in a browser on another computer. A connected flow sends its tool requests
to the service you configured. If an interrupted tool call may already have
changed something there, check the destination before retrying the write.
[Browser setup](INSTALL-ANDROID.md#browser-workflows) · [Your data on Android](ANDROID-DATA.md)

## Where to go next

Open the bundle in **Flow Review** to click through the graph and read the
prompts alongside their tools. For the shortest source walkthrough, follow
**Anatomy of a flow** through a single tool-free summary task. If you use Moray,
its optional source connector can supply flows to the same runtime.
[Flow Review](../apps/flow-review/README.md) · [Anatomy of a flow](ANATOMY-OF-A-FLOW.md) · [Moray connector](MORAY-SOURCE-CONNECTOR.md)
