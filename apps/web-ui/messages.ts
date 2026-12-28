import { useState, useSyncExternalStore } from "react";
import {
  english,
  languages,
  matchLanguage,
  initialLanguage,
  type Selection,
  savePreference,
  type Language,
} from "./language";

const slot = /\{([a-zA-Z][a-zA-Z0-9_]*)\}/gu;
type Values = Record<string, string | number>;

// Local feedback can remain on screen during a language change. Keep its
// message and arguments until render. Server and user text stays literal.
export type Notice = string | { read: () => string };
export function display(value: Notice) {
  return typeof value === "string" ? value : value.read();
}
export class NoticeError extends Error {
  constructor(readonly notice: Notice) {
    super(display(notice));
  }
}
export function useNotice() {
  const [value, setValue] = useState<Notice>("");
  return [display(value), setValue] as const;
}

// Vite bundles each application's catalogues into its own static assets. The
// selected code never becomes a URL, an import path or a request parameter.
export function createMessages<Key extends string>(
  source: Record<Key, string>,
  files: Record<string, Partial<Record<NoInfer<Key>, string>>>,
  title: NoInfer<Key>,
  embedded = false,
) {
  // Never offer a partial catalogue during development. Release checks also
  // require every language, every key and the original placeholder set.
  const keys = Object.keys(source) as Key[];
  const choices = languages.filter(({ code }) => {
    if (code === english.code) return true;
    const catalog = files["./locales/" + code + ".json"];
    return (
      catalog &&
      keys.every(
        (key) => typeof catalog[key] === "string" && catalog[key].trim(),
      )
    );
  });
  const available = (code: string) =>
    choices.some((item) => item.code === code);
  let language: Selection = embedded ? english : initialLanguage();
  const listeners = new Set<() => void>();
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  };
  const current = () => language;
  const useLanguage = () => useSyncExternalStore(subscribe, current);

  function template(key: Key) {
    return files["./locales/" + language.code + ".json"]?.[key] ?? source[key];
  }
  // Isolate inserted names and IDs from punctuation and surrounding RTL prose.
  // Interpolation is single-pass: braces inside a value remain literal.
  function t(key: Key, values: Values = {}) {
    const message = template(key);
    return message.replace(slot, (token, name) => {
      if (!Object.hasOwn(values, name)) return token;
      const value = String(values[name]);
      return language.dir === "rtl" ? "\u2068" + value + "\u2069" : value;
    });
  }
  function notice(key: Key, values?: Values): Notice {
    return { read: () => t(key, values) };
  }
  // Rich slots are React children provided by the caller. A catalogue cannot
  // create elements, attributes or links.
  function parts<T>(key: Key, children: Record<string, T>): (string | T)[] {
    return template(key)
      .split(slot)
      .map((part, i) =>
        i % 2 && Object.hasOwn(children, part) ? children[part] : part,
      );
  }
  function apply(next: Language) {
    language = available(next.code) ? next : english;
    if (typeof document !== "undefined") {
      document.documentElement.lang = language.code;
      document.documentElement.dir = language.dir;
      document.title = "trollm · " + t(title);
    }
    listeners.forEach((listener) => listener());
  }
  apply(language);
  function choose(code: string) {
    if (embedded || !available(code)) return;
    const next = savePreference(code);
    if (next) apply(next);
  }
  function fromPhone(tag: unknown) {
    if (embedded) apply(matchLanguage(tag) ?? english);
  }
  return {
    t,
    notice,
    parts,
    current,
    useLanguage,
    menu: { choices, choose },
    fromPhone,
  };
}
