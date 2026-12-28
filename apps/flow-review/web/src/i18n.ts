import { createMessages } from "../../../web-ui/messages";
import source from "./locales/en.json";
import controls from "./product-controls.json";
export { LanguagePicker } from "../../../web-ui/LanguagePicker";

const files = import.meta.glob<typeof source>("./locales/*.json", {
  eager: true,
  import: "default",
});
export const embedded =
  typeof location !== "undefined" &&
  location.origin === "https://editor.trollm.invalid";
export { NoticeError, useNotice, type Notice } from "../../../web-ui/messages";

export const { t, notice, parts, useLanguage, current, menu, fromPhone } =
  createMessages(source, files, "editor.title", embedded);

// Quote the labels shown on the receiving device. They are generated from
// its own catalogue, independently of the surrounding editor instructions.
const controlsByLanguage: Record<string, typeof controls.en> = controls;
export function productControls() {
  return controlsByLanguage[current().code] ?? controls.en;
}

// The standalone worker also ships in the website's editor kit. Translate its
// three UI errors here and preserve every diagnostic supplied by Wasm.
const workerKeys = [
  "editorError.load",
  "editorError.limit",
  "editorError.validation",
] as const;
export function workerMessage(message: string) {
  const key = workerKeys.find((key) => source[key] === message);
  return key ? notice(key) : message;
}
