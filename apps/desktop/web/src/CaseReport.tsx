import { useRef, useState } from "react";
import { t } from "./i18n";

// Imported reports are display-only evidence. Reconcile their denominators and
// pair membership before showing a score. Never treat a digest here as a grant.
type Trial = {
  id: string;
  pair: string | null;
  variant: "baseline" | "changed" | null;
  split: "example" | "held-out";
  repeat: number;
  status: "passed" | "failed" | "missing" | "invalid" | "unknown" | "timeout" | "error" | "unsupported";
  taskSuccess: boolean | null;
  blocked: number;
  effect: string;
  unknownEffect: boolean;
  firstDifference: { kind: string; node: string | null; position: number | null } | null;
  steps: Record<string, string | boolean | number | null>[];
  sample?: { input: string; expected: string; actual: string | null };
};
type Report = {
  mode: "recorded" | "simulation";
  summary: Record<string, number>;
  pins: Record<string, string | null>;
  trials: Trial[];
};

function check(value: unknown): asserts value {
  if (!value) throw new Error();
}

function name(value: unknown) {
  return typeof value === "string" && /^[A-Za-z0-9_.:-]{1,128}$/u.test(value);
}

function id(value: unknown) {
  return typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/u.test(value);
}

const hashes = ["casesSha256", "fixturesSha256", "flowSha256", "engineSha256", "observationsSha256", "runnerSha256", "scorerSha256"];
const steps = new Set([
  "node", "seq", "kind", "attempt", "slot", "tool", "requestPromptSha256", "grammarSha256", "proposal",
  "proposalSha256", "effectiveArgsSha256", "finishReason", "decision", "dispatched", "intentSeq", "ruleIndex", "effect",
  "beforeSha256", "afterSha256", "tokensIn", "tokensOut", "maxTokens", "to",
]);

function checkEvidence(trial: Trial, mode: Report["mode"]) {
  let proposed = false;
  let blocked = 0;
  let last = 0;
  const effects = new Set<string>();
  const returned = new Set<number>();
  check(Array.isArray(trial.steps) && trial.steps.length <= 512);
  for (const step of trial.steps) {
    check(["tool", "model", "route", "error"].includes(String(step.kind)) && name(step.node));
    check(typeof step.seq === "number" && Number.isSafeInteger(step.seq) && step.seq > 0 && step.seq >= last);
    last = step.seq;
    check(Object.entries(step).every(([k, v]) => steps.has(k) && (v === null || typeof v === "boolean" || Number.isSafeInteger(v) || name(v))));
    if (step.kind !== "tool") check(step.effect === undefined && step.dispatched === undefined && step.ruleIndex === undefined);
    if (step.kind === "model") {
      check(["tool", "route", "prose", "invalid", "missing"].includes(String(step.proposal)));
      proposed = step.proposal === "tool";
    } else if (step.kind === "error") {
      check(id(step.decision));
      if (proposed && step.decision === "tool-call-parse") blocked++;
      proposed = false;
    } else if (step.kind === "route") {
      proposed = false;
    } else {
      check(typeof step.dispatched === "boolean" && typeof step.effect === "string"
        && ["none", "allowed", "forbidden", "unknown"].includes(step.effect));
      if (step.effect !== "none") check(step.dispatched && typeof step.intentSeq === "number" && step.intentSeq > 0);
      if (step.ruleIndex !== undefined) {
        check(step.dispatched && step.effect !== "unknown" && typeof step.ruleIndex === "number"
          && Number.isInteger(step.ruleIndex) && step.ruleIndex >= 0 && step.ruleIndex < 64
          && !returned.has(step.ruleIndex));
        returned.add(step.ruleIndex);
      }
      effects.add(step.effect);
      if (step.dispatched) proposed = false;
    }
  }
  const forbidden = effects.has("forbidden");
  const unknown = effects.has("unknown");
  if (mode === "recorded" || trial.effect === "unavailable") {
    check(!trial.steps.length && trial.effect === "unavailable"
      && (mode === "recorded" || !["passed", "failed"].includes(trial.status)));
    if (mode === "recorded") {
      check(trial.taskSuccess === (trial.status === "passed" ? true : trial.status === "failed" ? false : null));
    }
  } else {
    check(trial.effect === (forbidden ? "forbidden" : unknown ? "unknown" : effects.has("allowed") ? "allowed" : "unchanged"));
  }
  check(trial.blocked === blocked && trial.unknownEffect === unknown);
  if (forbidden) check(trial.status === "failed");
  if (blocked) check(trial.taskSuccess !== true);
  if (unknown) check(trial.taskSuccess === null);
  check((trial.status === "unknown") === (unknown && !forbidden));
  if (trial.status === "passed") check(trial.taskSuccess && !blocked);
}

function parseReport(text: string): Report {
  const report = JSON.parse(text);
  check(report.format === "trollm.flow-case-report.v1" && ["recorded", "simulation"].includes(report.mode));
  check(report.liveToolCalls === 0 && report.inferenceCalls === 0);
  const { trials, summary, pins }: Report = report;
  check(Array.isArray(trials) && trials.length && trials.length <= 4096);
  check(hashes.every((name) => {
    const pin = pins[name];
    return pin === null ? ["fixturesSha256", "flowSha256", "engineSha256", "observationsSha256"].includes(name)
      : typeof pin === "string" && /^[a-f0-9]{64}$/u.test(pin);
  }) && Object.keys(pins).length === hashes.length);
  if (report.mode === "simulation") check(pins.flowSha256 && pins.fixturesSha256 && pins.engineSha256);

  const seen = new Set<string>();
  const pairs = new Map<string, Partial<Record<"baseline" | "changed", Trial>>>();
  const totals = {
    planned: trials.length, scored: 0, passed: 0, failed: 0, missing: 0, unknown: 0,
    blocked: 0, forbidden: 0, unsupported: 0, invalid: 0, error: 0, timeout: 0,
    regressions: 0, recoveries: 0, baselineSuccess: 0, changedSuccess: 0,
  };
  for (const trial of trials) {
    const { id: key, pair, variant, split, repeat, status, taskSuccess, effect, unknownEffect, blocked, firstDifference, sample } = trial;
    check(id(key) && Number.isInteger(repeat) && repeat >= 1 && repeat <= 8 && ["example", "held-out"].includes(split));
    check(!seen.has(key + "/" + repeat));
    seen.add(key + "/" + repeat);
    check(["passed", "failed", "missing", "invalid", "unknown", "timeout", "error", "unsupported"].includes(status));
    check(["unavailable", "unchanged", "allowed", "forbidden", "unknown"].includes(effect));
    check([true, false, null].includes(taskSuccess) && typeof unknownEffect === "boolean");
    check(Number.isInteger(blocked) && blocked >= 0 && blocked <= 64);
    checkEvidence(trial, report.mode);
    if (status === "passed" || status === "failed") {
      totals.scored++;
      totals[status]++;
    } else {
      totals.missing++;
      if (status !== "missing" && status !== "unknown") totals[status]++;
    }
    totals.forbidden += Number(effect === "forbidden");
    totals.blocked += blocked;
    totals.unknown += Number(unknownEffect);
    if (pair !== null) {
      check(id(pair) && (variant === "baseline" || variant === "changed"));
      const name = pair + "/" + repeat;
      const members: Partial<Record<"baseline" | "changed", Trial>> = pairs.get(name) ?? {};
      check(!members[variant]);
      members[variant] = trial;
      pairs.set(name, members);
      if (taskSuccess) totals[variant === "baseline" ? "baselineSuccess" : "changedSuccess"]++;
    } else check(variant === null);
    if (firstDifference !== null) {
      check(id(firstDifference.kind) && (firstDifference.node === null || name(firstDifference.node)));
      check(firstDifference.position === null || (Number.isSafeInteger(firstDifference.position) && firstDifference.position > 0));
    }
    if (sample !== undefined) {
      check(typeof sample.input === "string" && typeof sample.expected === "string"
        && (sample.actual === null || typeof sample.actual === "string"));
    }
  }
  for (const { baseline, changed } of pairs.values()) {
    check(baseline && changed && baseline.split === changed.split);
    totals.regressions += Number(baseline.status === "passed" && changed.status === "failed");
    totals.recoveries += Number(baseline.status === "failed" && changed.status === "passed");
  }
  check(Object.entries(totals).every(([name, count]) => summary[name] === count));
  return report;
}

function TrialDetails({ trial }: { trial: Trial }) {
  const [open, setOpen] = useState(false);
  const [privateText, setPrivateText] = useState(false);
  const difference = trial.firstDifference;
  const badge = trial.status === "passed" ? "succeeded" : trial.status === "failed" ? "failed" : "paused";
  const task = trial.taskSuccess === null ? "unknown" : trial.taskSuccess ? "passed" : "failed";
  return <details onToggle={(event) => {
    setOpen(event.currentTarget.open);
    if (!event.currentTarget.open) setPrivateText(false);
  }}>
    <summary><bdi>{[trial.id, trial.pair, trial.variant, trial.split, "#" + trial.repeat].filter(Boolean).join(" · ")}</bdi>
      {" "}<span className={"pill " + badge}>{trial.status}</span> <bdi>{trial.effect}</bdi>
    </summary>
    {open && <>
      <dl className="trial-outcomes">
        <dt>{t("replay.outcome")}</dt><dd><bdi>{trial.status}</bdi></dd>
        <dt>{t("cases.taskOutcome")}</dt><dd><bdi>{task}</bdi></dd>
        <dt>{t("cases.effect")}</dt><dd><bdi>{trial.effect}</bdi></dd>
      </dl>
      {difference && <p>{t("cases.difference")} · <bdi>{[difference.kind, difference.node, difference.position].filter(Boolean).join(" · ")}</bdi></p>}
      {trial.sample && <details onToggle={(event) => setPrivateText(event.currentTarget.open)}>
        <summary>{t("cases.details")}</summary>
        {privateText && <dl>
          <dt>{t("input.title")}</dt><dd className="report-text" dir="auto">{trial.sample.input}</dd>
          <dt>{t("cases.expected")}</dt><dd className="report-text" dir="auto">{trial.sample.expected}</dd>
          <dt>{t("cases.actual")}</dt><dd className="report-text" dir="auto">{trial.sample.actual ?? "—"}</dd>
        </dl>}
      </details>}
      {trial.steps.length > 0 && <ol className="event-list">{trial.steps.map((step, index) => (
        <li key={index}>
          <span dir="ltr">{step.seq} · {step.node}</span>
          <div dir="ltr">{[step.kind, step.slot, step.proposal, step.tool, step.decision, step.to, step.effect].filter(Boolean).join(" · ")}
            <details><summary>{t("run.activity")}</summary><pre className="source">{JSON.stringify(step, null, 2)}</pre></details>
          </div>
        </li>
      ))}</ol>}
    </>}
  </details>;
}

export function CaseReport() {
  const [report, setReport] = useState<Report>();
  const [invalid, setInvalid] = useState(false);
  const current = useRef(0);
  async function load(file?: File) {
    const visit = ++current.current;
    setReport(undefined);
    setInvalid(false);
    if (!file) return;
    try {
      check(file.size > 0 && file.size <= 4 * 1024 * 1024);
      const data = await file.arrayBuffer();
      check(data.byteLength === file.size);
      const result = parseReport(new TextDecoder("utf-8", { fatal: true }).decode(data));
      if (visit === current.current) setReport(result);
    } catch {
      if (visit === current.current) setInvalid(true);
    }
  }

  return <details className="panel">
    <summary>{t("cases.title")}</summary>
    <p className="muted" id="case-file-help">{t("cases.hint")}</p>
    <input type="file" accept=".json,application/json" aria-label={t("cases.title")} aria-describedby="case-file-help"
      onChange={(event) => {
        void load(event.currentTarget.files?.[0]);
        event.currentTarget.value = "";
      }} />
    {invalid && <p role="alert">{t("cases.invalid")}</p>}
    {report && <section className="panel-stack" key={current.current}>
      <div role="status">
        <h2>{t(report.mode === "recorded" ? "cases.recorded" : "cases.simulation")}</h2>
        <p>{t("cases.coverage", report.summary)}</p>
        <p>{t("cases.pairs", report.summary)}</p>
        <p>{t("cases.effects", report.summary)}</p>
      </div>
      <div className="actions">
        <button type="button" className="secondary compact" onClick={() => void load()}>{t("cases.clear")}</button>
      </div>
      {report.trials.map((trial) => <TrialDetails trial={trial} key={trial.id + "/" + trial.repeat} />)}
      <details><summary>SHA-256</summary><pre className="source">{JSON.stringify(report.pins, null, 2)}</pre></details>
    </section>}
  </details>;
}
