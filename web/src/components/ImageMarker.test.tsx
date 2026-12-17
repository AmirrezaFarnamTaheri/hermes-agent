// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ImageMarker } from "./ImageMarker";

it("maps pointer and keyboard moves to image pixels and releases the preview on scope changes", async () => {
  const host = document.createElement("div");
  const root = createRoot(host);
  const image = document.createElement("img");
  Object.defineProperties(image, { naturalWidth: { value: 800 }, naturalHeight: { value: 600 } });
  const arc = vi.fn();
  const clearRect = vi.fn();
  const revoke = vi.fn();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("URL", { createObjectURL: () => "blob:local", revokeObjectURL: revoke });
  vi.stubGlobal("Image", class { constructor() { return image; } });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    clearRect, arc, drawImage: vi.fn(), beginPath: vi.fn(), stroke: vi.fn(),
  } as unknown as CanvasRenderingContext2D);
  try {
    await act(async () => root.render(<ImageMarker key="one" />));
    const input = host.querySelector("input")!;
    Object.defineProperty(input, "files", { value: [new File(["x"], "map.png", { type: "image/png" })] });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    await act(async () => { image.dispatchEvent(new Event("load")); });
    const canvas = host.querySelector("canvas")!;
    canvas.getBoundingClientRect = () => new DOMRect(10, 20, 400, 300);
    await act(async () => {
      canvas.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: 110, clientY: 170 }));
    });
    expect(arc.mock.lastCall?.slice(0, 2)).toEqual([200, 300]);
    await act(async () => {
      canvas.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "ArrowRight" }));
    });
    expect(arc.mock.lastCall?.slice(0, 2)).toEqual([208, 300]);
    expect(clearRect).toHaveBeenCalledTimes(3);
    const save = Array.from(host.querySelectorAll("button")).find(b => b.textContent === "Save PNG")!;
    const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.spyOn(canvas, "toBlob")
      .mockImplementationOnce(callback => callback(null))
      .mockImplementationOnce(callback => callback(new Blob(["png"])));
    await act(async () => save.click());
    expect(host.textContent).toContain("Could not save");
    expect(download).not.toHaveBeenCalled();
    vi.useFakeTimers();
    await act(async () => save.click());
    expect(download).toHaveBeenCalledOnce();
    expect(host.textContent).not.toContain("Could not save");
    expect(revoke).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    expect(revoke).toHaveBeenCalledOnce();
    await act(async () => root.render(<ImageMarker key="two" />));
    expect(host.querySelector("canvas")).toBeNull();
    expect(revoke).toHaveBeenCalledWith("blob:local");
  } finally {
    vi.useRealTimers();
    await act(async () => root.unmount());
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  }
});
