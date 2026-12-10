import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../../i18n/I18nContext";
import { ConfirmDialog } from "./dialog";
import type { DialogAnswer, DialogConfig } from "./dialog";

// v39 regression: the delete confirm used to render a hidden empty
// `required` input even for dialogs with no input, so the browser
// silently cancelled the form submit — clicking "Delete" fired no
// request and showed no error. Inputs must render only when the dialog
// actually has one, and a no-input confirm must submit/resolve.
function renderDialog(config: DialogConfig) {
  const onAnswer = vi.fn<(answer: DialogAnswer) => void>();
  render(
    <I18nProvider>
      <ConfirmDialog config={config} onAnswer={onAnswer} />
    </I18nProvider>,
  );
  return onAnswer;
}

describe("ConfirmDialog (v39 regression)", () => {
  it("a no-input confirm renders no input and submits true", () => {
    const onAnswer = renderDialog({
      title: "Delete this video?",
      text: "clip.mp4 will be removed from the server.",
      yes: "Delete",
      danger: true,
    });
    // No input at all — in particular no hidden required one.
    expect(document.querySelector("input")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onAnswer).toHaveBeenCalledWith(true);
  });

  it("a with-input confirm renders a visible required input and resolves its value", () => {
    const onAnswer = renderDialog({
      title: "Rename video",
      input: "old title",
      yes: "Save",
    });
    const input = screen.getByDisplayValue("old title") as HTMLInputElement;
    expect(input.required).toBe(true);
    expect(input.type).not.toBe("hidden");
    fireEvent.change(input, { target: { value: "new title" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onAnswer).toHaveBeenCalledWith("new title");
  });

  it("a with-input confirm does not resolve while the value is empty", () => {
    const onAnswer = renderDialog({ title: "Rename video", input: "x", yes: "Save" });
    const input = screen.getByDisplayValue("x") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "" } });
    // The form's required validation blocks the submit (jsdom reports the
    // form invalid); the dialog must not resolve with an empty value.
    const form = input.closest("form") as HTMLFormElement;
    expect(form.checkValidity()).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it("cancel resolves null", () => {
    const onAnswer = renderDialog({ title: "Delete this video?", yes: "Delete", danger: true });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onAnswer).toHaveBeenCalledWith(null);
  });

  it("two-input dialogs resolve both values", () => {
    const onAnswer = renderDialog({
      title: "Edit contact",
      input: "Sultan",
      input2: "+966500000000",
      yes: "Save",
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onAnswer).toHaveBeenCalledWith({ a: "Sultan", b: "+966500000000" });
  });
});
