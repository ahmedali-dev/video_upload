import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Dropdown } from "./Dropdown";

// Phase (f) unified the dashboard and upload dropdown copies into this
// one component. The upload page passes `id` so its <label htmlFor>
// keeps pointing at a hidden native <select> state holder; dashboard
// callers pass no id and get no select.
const OPTIONS = [
  { value: "1", label: "One" },
  { value: "2", label: "Two" },
  { value: "3", label: "Three" },
];

describe("Dropdown (unified)", () => {
  it("opens, picks an option and closes", () => {
    const onChange = vi.fn<(value: string) => void>();
    render(<Dropdown value="1" options={OPTIONS} onChange={onChange} ariaLabel="Pick" />);
    expect(document.querySelector("select")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Pick" }));
    fireEvent.click(screen.getByRole("option", { name: /Three/ }));
    expect(onChange).toHaveBeenCalledWith("3");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("with id, renders the hidden native select as state holder", () => {
    const onChange = vi.fn<(value: string) => void>();
    render(
      <>
        <label htmlFor="parallel">Parallel</label>
        <Dropdown id="parallel" value="2" options={OPTIONS} onChange={onChange} />
      </>,
    );
    const select = document.getElementById("parallel") as HTMLSelectElement;
    expect(select.tagName).toBe("SELECT");
    expect(select.value).toBe("2");
    fireEvent.change(select, { target: { value: "3" } });
    expect(onChange).toHaveBeenCalledWith("3");
  });

  it("Escape closes without picking", () => {
    const onChange = vi.fn<(value: string) => void>();
    render(<Dropdown value="1" options={OPTIONS} onChange={onChange} ariaLabel="Pick" />);
    const btn = screen.getByRole("button", { name: "Pick" });
    fireEvent.click(btn);
    expect(screen.getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(btn, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
  });
});
