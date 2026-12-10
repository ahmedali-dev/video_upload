import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useI18n } from "../../i18n/I18nContext";
import { CloseDashIcon } from "./icons";

// Confirm/prompt dialog + toasts + video player, ported from the legacy
// dashboard. The v39 fix is baked in: the inputs render ONLY when the
// dialog actually has one — a hidden empty `required` input silently
// cancels form submit in the browser, which is how the delete confirm
// used to do nothing at all (no request fired, no error shown).

export interface DialogConfig {
  title: string;
  text?: string;
  input?: string;
  input2?: string;
  inputLabel?: string;
  input2Label?: string;
  input2Max?: number;
  yes?: string;
  icon?: ReactNode;
  danger?: boolean;
}

export type DialogAnswer = string | { a: string; b: string } | true | null;

export function ConfirmDialog(props: {
  config: DialogConfig;
  onAnswer: (answer: DialogAnswer) => void;
}) {
  const { t } = useI18n();
  const { config } = props;
  const ref = useRef<HTMLDialogElement>(null);
  const [value, setValue] = useState(config.input ?? "");
  const [value2, setValue2] = useState(config.input2 ?? "");
  const answerRef = useRef<DialogAnswer>(null);

  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    try {
      dlg.showModal();
    } catch {
      // jsdom (tests) has no showModal; the open attribute is enough there.
      dlg.setAttribute("open", "");
    }
    const input = dlg.querySelector<HTMLInputElement>("#dlgInput");
    if (input) {
      input.focus();
      input.select();
    }
  }, []);

  const finish = (answer: DialogAnswer): void => {
    answerRef.current = answer;
    const dlg = ref.current;
    // close() fires the close event, which resolves via onClose. jsdom
    // (tests) has neither showModal nor close — resolve directly there.
    if (dlg?.open && typeof dlg.close === "function") dlg.close();
    else props.onAnswer(answer);
  };

  return (
    <dialog
      ref={ref}
      className="confirm-dialog"
      aria-labelledby="dlgTitle"
      onClose={() => props.onAnswer(answerRef.current)}
      onCancel={() => {
        answerRef.current = null;
      }}
    >
      <form
        method="dialog"
        onSubmit={(e) => {
          e.preventDefault();
          finish(
            config.input2 !== undefined
              ? { a: value, b: value2 }
              : config.input !== undefined
                ? value
                : true,
          );
        }}
      >
        <h2 id="dlgTitle">{config.title}</h2>
        {config.text ? <p>{config.text}</p> : null}
        {config.input !== undefined ? (
          <>
            {config.inputLabel ? <label htmlFor="dlgInput">{config.inputLabel}</label> : null}
            <input
              id="dlgInput"
              value={value}
              required
              onChange={(e) => setValue(e.target.value)}
            />
          </>
        ) : null}
        {config.input2 !== undefined ? (
          <>
            {config.input2Label ? <label htmlFor="dlgInput2">{config.input2Label}</label> : null}
            <input
              id="dlgInput2"
              value={value2}
              maxLength={config.input2Max || 1000}
              onChange={(e) => setValue2(e.target.value)}
            />
          </>
        ) : null}
        <div className="actions">
          <button type="button" className="btn" onClick={() => finish(null)}>
            <span aria-hidden="true">
              <CloseDashIcon />
            </span>
            {t("cancelOne")}
          </button>
          <button type="submit" className={"btn " + (config.danger ? "danger" : "primary")}>
            {config.icon ? <span aria-hidden="true">{config.icon}</span> : null}
            {config.yes || t("save")}
          </button>
        </div>
      </form>
    </dialog>
  );
}

export interface Toast {
  id: number;
  kind: "ok" | "error" | "warn";
  title: string;
  detail?: string;
}

export function Toasts(props: { toasts: Toast[]; onDismiss: (id: number) => void }) {
  const { t } = useI18n();
  return (
    <div className="toasts" role="status" aria-live="polite">
      {props.toasts.map((toast) => (
        <div key={toast.id} className={"toast " + toast.kind}>
          <div className="tb">
            <b>{toast.title}</b>
            {toast.detail ? <div>{toast.detail}</div> : null}
          </div>
          <button
            type="button"
            className="lnk"
            aria-label={t("close")}
            onClick={() => props.onDismiss(toast.id)}
          >
            ×
          </button>
        </div>
      ))}
    </div>
  );
}

export function PlayerDialog(props: {
  src: string | null;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const ref = useRef<HTMLDialogElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const src = props.src;

  useEffect(() => {
    const dlg = ref.current;
    if (!dlg || !src) return;
    try {
      if (!dlg.open) dlg.showModal();
    } catch {
      dlg.setAttribute("open", "");
    }
    const video = videoRef.current;
    if (video) {
      video.src = src;
      void video.play().catch(() => undefined);
    }
  }, [src]);

  if (!src) return null;
  const close = (): void => {
    const video = videoRef.current;
    if (video) {
      video.pause();
      video.removeAttribute("src");
      video.load();
    }
    const dlg = ref.current;
    if (dlg?.open && typeof dlg.close === "function") dlg.close();
    props.onClose();
  };
  return (
    <dialog
      ref={ref}
      className="player-dialog"
      aria-label={t("play")}
      onClose={props.onClose}
      onCancel={() => {
        const video = videoRef.current;
        if (video) {
          video.pause();
          video.removeAttribute("src");
          video.load();
        }
      }}
    >
      <video ref={videoRef} controls playsInline />
      <div className="actions player-actions">
        <button type="button" className="btn" onClick={close}>
          <span aria-hidden="true">
            <CloseDashIcon />
          </span>
          {t("close")}
        </button>
      </div>
    </dialog>
  );
}
