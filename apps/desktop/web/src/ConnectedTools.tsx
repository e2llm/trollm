import { useEffect, useRef, useState } from "react";
import { flowPath, json, type Api, type ConnectionStatus } from "./api";
import { current, t } from "./i18n";

interface ToolCheck {
  name: string;
  visible: boolean | null;
  changed: boolean;
  invalid: boolean;
  arguments: string[];
  headers: string[];
  review: boolean;
  hints: Record<string, boolean>;
}

interface Report {
  status: "ready" | "attention" | "unavailable";
  issue: "login" | "protocol" | "capability" | "unused" | "incomplete" | null;
  checkedAt: number;
  protocol: string | null;
  expectedProtocol: string | null;
  tools: ToolCheck[];
}

function Tool({ tool }: { tool: ToolCheck }) {
  const hints = Object.entries(tool.hints);
  return <li>
    <strong><bdi>{tool.name}</bdi></strong>
    {tool.visible !== null && <> · {tool.visible ? t("toolCheck.visible") : t("toolCheck.missing")}</>}
    {tool.changed && <p>{t("toolCheck.changed")}</p>}
    {tool.invalid && <p>{t("toolCheck.invalid")}</p>}
    {tool.arguments.length > 0 && <p>{t("toolCheck.arguments")} · <bdi>{tool.arguments.join(", ")}</bdi></p>}
    {tool.headers.length > 0 && <p>{t("toolCheck.headers")} · <bdi dir="ltr">{tool.headers.join(", ")}</bdi></p>}
    {tool.review && <p>{t("toolCheck.review")}</p>}
    {hints.length > 0 && <p className="subtle">{t("toolCheck.hints")}{" "}
      <bdi dir="ltr">{hints.map(([key, value]) => key + "=" + String(value)).join(" · ")}</bdi>
    </p>}
  </li>;
}

// A check is disposable. The parent keys it by the installed revision,
// endpoint and vault generation. Refreshing setup never sends another POST.
export function ConnectedTools({ api, sha, connection, selection }: {
  api: Api;
  sha: string;
  connection: ConnectionStatus;
  selection: string;
}) {
  const [report, setReport] = useState<Report>();
  const [checking, setChecking] = useState(false);
  const [failed, setFailed] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function check() {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setChecking(true);
    setReport(undefined);
    setFailed(false);
    try {
      const result = await api<Report>(flowPath(sha) + "/check-tools", {
        ...json("POST", { name: connection.name, selection }),
        signal: controller.signal,
      });
      setReport(result);
    } catch {
      setFailed(true);
    } finally {
      pending.current = null;
      setChecking(false);
    }
  }

  return <div className="form-stack connection-form">
    <p className="subtle">{t("toolCheck.explain", { value: new URL(connection.url).origin })}</p>
    <button type="button" className="secondary compact" disabled={checking} onClick={() => void check()}>
      {t("toolCheck.action")}
    </button>
    <div role="status">
      {checking && t("toolCheck.checking")}
      {failed && <p>{t("toolCheck.unavailable")} · {t("toolCheck.incomplete")}</p>}
      {report && <>
        <strong>{t(`toolCheck.${report.status}`)}</strong>
        <p className="subtle">{t("toolCheck.when", {
          value: new Date(report.checkedAt).toLocaleString(current().code),
        })}{report.protocol && <> · <bdi dir="ltr">MCP {report.protocol}</bdi></>}</p>
        {report.issue && <p>{t(`toolCheck.${report.issue}`)}
          {report.issue === "protocol" && report.expectedProtocol && <> <bdi dir="ltr">MCP {report.expectedProtocol}</bdi></>}
        </p>}
        {report.tools.length > 0 && <ul>{report.tools.map((tool) => <Tool key={tool.name} tool={tool} />)}</ul>}
      </>}
    </div>
  </div>;
}
