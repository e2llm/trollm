import manifest from "./manifest.json";

export type Language = (typeof manifest.locales)[number];
export type Selection = Language & { suggestion?: Language };
export const languages = manifest.locales;
const choices = new Map(languages.map((language) => [language.code, language]));
const aliases = new Map(
  languages.flatMap((language) =>
    [language.code, ...language.aliases].map(
      (name) => [name.toLowerCase(), language] as const,
    ),
  ),
);
export const english = choices.get(manifest.default)!;
const storageKey = "trollm.ui.language";
const cookiePrefix = "__Secure-trollm-language=";

function hosted() {
  return (
    typeof location !== "undefined" &&
    (location.origin === "https://camp.trollm.im" ||
      location.origin === "https://trollm.im")
  );
}

// Only preferences already chosen from the menu select an interface language.
// Browser locales are suggestions. In particular, never select a different
// script for e.g. Traditional Chinese or Cyrillic Uzbek.
export function matchLanguage(tag: unknown) {
  if (typeof tag !== "string") return;
  const exact = aliases.get(tag.toLowerCase());
  if (exact) return exact;
  try {
    const requested = new Intl.Locale(tag);
    const candidate =
      aliases.get(requested.baseName.toLowerCase()) ??
      aliases.get(requested.language);
    if (
      candidate &&
      requested.maximize().script ===
        new Intl.Locale(candidate.code).maximize().script
    )
      return candidate;
  } catch {
    // A malformed or unsupported tag has no match.
  }
}

function remember(code: string) {
  try {
    if (localStorage.getItem(storageKey) !== code)
      localStorage.setItem(storageKey, code);
  } catch {
    // The current tab still has the selection.
  }
}

function preference() {
  if (typeof document === "undefined") return;
  if (hosted()) {
    try {
      const field = document.cookie
        .split(/;\s*/)
        .find((item) => item.startsWith(cookiePrefix));
      if (field !== undefined) {
        const chosen = choices.get(field.slice(cookiePrefix.length));
        if (chosen) remember(chosen.code);
        return chosen;
      }
    } catch {
      // Cookies may be blocked even if same-origin storage works.
    }
  }
  try {
    return choices.get(localStorage.getItem(storageKey) ?? "");
  } catch {
    return;
  }
}

export function initialLanguage(): Selection {
  const saved = preference();
  if (saved) return saved;
  if (typeof navigator === "undefined") return english;
  const suggestion = (navigator.languages ?? [navigator.language])
    .map(matchLanguage)
    .find(Boolean);
  return suggestion && suggestion !== english
    ? { ...english, suggestion }
    : english;
}

export function savePreference(code: string) {
  const chosen = choices.get(code);
  if (!chosen) return;
  remember(chosen.code);
  if (hosted()) {
    try {
      document.cookie =
        cookiePrefix +
        chosen.code +
        "; Domain=trollm.im; Path=/; Secure; SameSite=Lax; Max-Age=15552000";
    } catch {
      // Sharing with the manuals and Camp is optional.
    }
  }
  return chosen;
}
