// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  initialLanguage,
  languages,
  matchLanguage,
  savePreference,
} from "../../../web-ui/language";
import { createMessages } from "../../../web-ui/messages";

const key = "trollm.ui.language";
const prefix = "__Secure-trollm-language=";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("language preference shared by the local interfaces", () => {
  it("resolves only declared languages and compatible scripts", () => {
    expect(languages).toHaveLength(29);
    for (const language of languages) {
      for (const tag of [language.code, ...language.aliases]) {
        expect(matchLanguage(tag.toLowerCase())).toBe(language);
      }
    }
    expect(matchLanguage("de-AT")?.code).toBe("de");
    expect(matchLanguage("es-MX-u-nu-latn")?.code).toBe("es-419");
    for (const tag of [
      null,
      {},
      "uz-Cyrl",
      "zh-TW",
      "zh-Hant",
      "../ja",
      "en?key=a",
    ]) {
      expect(matchLanguage(tag)).toBeUndefined();
    }
  });

  it("suggests a browser match while English remains the default and respects an explicit English choice", () => {
    vi.spyOn(navigator, "languages", "get").mockReturnValue([
      "zh-Hant",
      "es-MX",
    ]);
    expect(initialLanguage()).toMatchObject({
      code: "en",
      suggestion: { code: "es-419" },
    });
    expect(localStorage.length).toBe(0);
    savePreference("en");
    expect(initialLanguage().suggestion).toBeUndefined();
  });

  it.each(["https://camp.trollm.im", "https://trollm.im"])(
    "shares only fixed codes at %s",
    (origin) => {
      vi.stubGlobal("location", { origin });
      const read = vi
        .spyOn(document, "cookie", "get")
        .mockReturnValue("other=data; " + prefix + "he");
      const write = vi
        .spyOn(document, "cookie", "set")
        .mockImplementation(() => {});
      localStorage.setItem(key, "ja");
      expect(initialLanguage()).toMatchObject({ code: "he", dir: "rtl" });
      expect(localStorage.getItem(key)).toBe("he");
      read.mockReturnValue(prefix + "he-IL");
      expect(initialLanguage().code).toBe("en");
      expect(savePreference("ja; Domain=elsewhere")).toBeUndefined();
      expect(write).not.toHaveBeenCalled();
      savePreference("ar");
      expect(write).toHaveBeenCalledExactlyOnceWith(
        prefix +
          "ar; Domain=trollm.im; Path=/; Secure; SameSite=Lax; Max-Age=15552000",
      );
    },
  );

  it.each([
    "https://camp.trollm.im.example",
    "http://camp.trollm.im",
    "http://127.0.0.1:5173",
  ])("keeps %s independent", (origin) => {
    vi.stubGlobal("location", { origin });
    const read = vi.spyOn(document, "cookie", "get");
    const write = vi.spyOn(document, "cookie", "set");
    localStorage.setItem(key, "unknown");
    expect(initialLanguage().code).toBe("en");
    savePreference("ja");
    expect(initialLanguage().code).toBe("ja");
    expect(read).not.toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
  });

  it("does not offer or persist a missing or incomplete language", () => {
    const ui = createMessages(
      { title: "Title", body: "Body" },
      {
        "./locales/he.json": { title: "כותרת" },
      },
      "title",
    );
    expect(ui.menu.choices.map(({ code }) => code)).toEqual(["en"]);
    ui.menu.choose("he");
    expect(ui.current().code).toBe("en");
    expect(localStorage.length).toBe(0);
  });

  it("interpolates values once and treats rich slots as children when storage is unavailable", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("disabled");
    });
    const source = {
      title: "Desktop",
      body: "Name {name}",
      hint: "Read {link}",
    };
    const ui = createMessages(
      source,
      {
        "./locales/he.json": {
          title: "מחשב",
          body: "{name} שם",
          hint: "{link} קישור",
        },
      },
      "title",
    );
    ui.menu.choose("he");
    expect(document.documentElement.dir).toBe("rtl");
    expect(ui.t("body", { name: "{name} <script>" })).toBe(
      "\u2068{name} <script>\u2069 שם",
    );
    const link = { element: "a" };
    expect(ui.parts("hint", { link })).toEqual(["", link, " קישור"]);
    ui.menu.choose("en");
    expect(document.documentElement.dir).toBe("ltr");
    expect(ui.t("body", { name: "A" })).toBe("Name A");
  });
});
