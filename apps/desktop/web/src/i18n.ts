import { createMessages, display } from "../../../web-ui/messages";
import source from "./locales/en.json";
export { LanguagePicker } from "../../../web-ui/LanguagePicker";

const files = import.meta.glob<typeof source>("./locales/*.json", {
  eager: true,
  import: "default",
});
export { NoticeError, useNotice, type Notice } from "../../../web-ui/messages";

export const { t, notice, useLanguage, menu, current } = createMessages(
  source,
  files,
  "ui.desktop",
);

export type MessageKey = keyof typeof source;

// These fields have a bounded vocabulary of host-provided status text. Keep
// unrecognized responses, authored content and raw diagnostics untouched.
const statuses = new Map(
  (Object.keys(source) as MessageKey[])
    .filter((key) => /^(request|blocker|access)\./.test(key))
    .map((key) => [source[key], key]),
);
export function hostNotice(value: string) {
  const key = statuses.get(value);
  return key ? notice(key) : value;
}
export function hostStatus(value: string) {
  return display(hostNotice(value));
}
