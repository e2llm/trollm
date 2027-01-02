import { t, useLanguage, menu, LanguagePicker } from "./i18n";
import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { App, ColorTheme } from "./App";
import type { ReviewSession } from "./useReviewNotes";
import { Editor } from "./Editor";
import { Traces } from "./Traces";
import fuzz from "./trollm_fuzz.webp";
import "./editor.css";
import { embedded } from "./android-editor";

if (!embedded && import.meta.env.PROD && "serviceWorker" in navigator) {
  // A denied cache must never prevent opening or exporting a draft.
  void navigator.serviceWorker
    .register("./offline.js", { scope: "./" })
    .catch(() => {});
}

function tab() {
  return location.hash === "#catalog"
    ? "catalog"
    : location.hash === "#traces"
      ? "traces"
      : location.hash === "#review"
        ? "review"
        : "edit";
}
function Workspace() {
  const language = useLanguage();
  const notes = useRef<ReviewSession>(null);
  const [page, setPage] = useState(tab);
  const [review, setReview] = useState<"catalog" | "review" | undefined>(() =>
    page === "catalog" || page === "review" ? page : undefined,
  );
  useEffect(() => {
    function changed() {
      const next = tab();
      if (next === "review" || next === "catalog") {
        // Switching the review mode replaces its React tree. A hash change
        // bypasses the browser's beforeunload safeguard.
        if (
          review &&
          review !== next &&
          notes.current?.unsaved &&
          !window.confirm(t("feedback.leave"))
        ) {
          history.replaceState(history.state, "", "#" + review);
          setPage(review);
          return;
        }
        setReview(next);
      }
      setPage(next);
      window.scrollTo(0, 0);
    }
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, [review]);
  const reviewing = page === "review" || page === "catalog";
  return (
    <>
      <div className="studio" hidden={reviewing}>
        {!reviewing && (
          <header>
            <a href="#edit" className="brand">
              <img src={fuzz} width="42" height="42" alt="" />
              trollm
            </a>
            <nav aria-label={t("ui.workspace")} className="header-actions">
              <a
                aria-current={page === "edit" ? "page" : undefined}
                href="#edit"
              >
                {t("ui.edit")}
              </a>
              <a href="#review">{t("ui.review")}</a>
              <a
                aria-current={page === "traces" ? "page" : undefined}
                href="#traces"
              >
                {t("ui.traces")}
              </a>
            </nav>
            <div className="header-actions display-controls">
              <LanguagePicker
                language={language}
                label={t("ui.language")}
                {...menu}
              />
              <ColorTheme />
            </div>
          </header>
        )}
        <div className="studio-main" role="main" hidden={page !== "edit"}>
          <Editor />
        </div>
        {page === "traces" && (
          <div className="studio-main" role="main">
            <Traces />
          </div>
        )}
        <footer>
          {t("ui.local")} ·{" "}
          <a href="editor/LICENSE.txt">{t("ui.editorLicenses")}</a> ·{" "}
          <a href="third-party-notices.txt">{t("ui.webLicenses")}</a> ·{" "}
          <a href="perfetto/LICENSE.txt">{t("ui.perfettoLicense")}</a>
        </footer>
      </div>
      {review && (
        <div className="review-workspace" hidden={!reviewing}>
          <App ref={notes} key={review} local={review === "review"} />
        </div>
      )}
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {embedded ? (
      <div className="studio phone-editor">
        <div className="studio-main" role="main">
          <Editor />
        </div>
      </div>
    ) : (
      <Workspace />
    )}
  </StrictMode>,
);
