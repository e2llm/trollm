import { useEffect, useRef } from "react";
import type { Language, Selection } from "./language";
import "./language.css";

export function LanguagePicker({
  label,
  choices,
  language,
  choose,
}: {
  label: string;
  choices: Language[];
  language: Selection;
  choose: (code: string) => void;
}) {
  const picker = useRef<HTMLDetailsElement>(null);
  const summary = useRef<HTMLElement>(null);
  const { suggestion } = language;
  const options =
    suggestion && choices.includes(suggestion)
      ? [suggestion, ...choices.filter((item) => item !== suggestion)]
      : choices;

  function close() {
    if (picker.current) picker.current.open = false;
    summary.current?.focus();
  }
  useEffect(() => {
    const onOutside = (event: Event) => {
      const menu = picker.current;
      if (menu?.open && !menu.contains(event.target as Node)) menu.open = false;
    };
    document.addEventListener("click", onOutside);
    document.addEventListener("focusin", onOutside);
    return () => {
      document.removeEventListener("click", onOutside);
      document.removeEventListener("focusin", onOutside);
    };
  }, []);

  return (
    <details
      className="language-picker"
      ref={picker}
      onKeyDown={(event) => {
        if (event.key === "Escape") close();
      }}
    >
      <summary
        ref={summary}
        aria-label={label}
        aria-description={language.name}
        title={label}
      >
        <span aria-hidden="true">🌐</span> <bdi>{language.name}</bdi>
      </summary>
      <div className="language-options" role="group" aria-label={label}>
        {options.map(({ code, name, dir }) => (
          <button
            key={code}
            type="button"
            lang={code}
            dir={dir}
            data-language-choice={code}
            aria-current={code === language.code ? "true" : undefined}
            onClick={() => {
              close();
              choose(code);
            }}
          >
            {name}
          </button>
        ))}
      </div>
    </details>
  );
}
