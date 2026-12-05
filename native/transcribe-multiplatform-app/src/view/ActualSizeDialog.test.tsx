// Runs with bun: the icon explains itself, and the dialog draws the frame dot for dot around the captions.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, expect, it, vi } from "vitest";
import type { Settings } from "../backend/types.ts";
import { ActualSizeDialog, cssPixels } from "./ActualSizeDialog.tsx";

const SETTINGS: Settings = {
  palette: [
    {
      fill: "#111111",
      fill_width: 0,
      outline: "#222222",
      outline_width: 0.1,
      rim: null,
      rim_width: 0.034,
      shadow: null,
      shadow_x: 0.03,
      shadow_y: -0.03,
      shadow_blur: 5,
      font_family: null,
      font_ratio: null,
      backing: null,
    },
  ],
  font_family: "Sans",
  font_ratio: 0.05,
  backing: { enabled: false, color: "#000000", opacity: 0.5 },
  row_spacing: 1.45,
  rows_share_left: true,
  width_ratio: 0.8,
  safe_left_percent: 5,
  safe_right_percent: 5,
  placement: { anchor: "video_bottom", offset_x_percent: 0, offset_y_percent: 0 },
  language: "auto",
  face_model: "yunet",
  model_dirs: [],
  active_profile: "",
  line_height: 1.448,
  separation_backend: "onnx",
  speaker_count: 1,
  subtitle_format: "fcpxml",
  ui_language: "",
  ui_theme: "system",
};

afterEach((): void => {
  cleanup();
  vi.unstubAllGlobals();
});

async function openDialog(): Promise<HTMLElement> {
  render(
    <main>
      <ActualSizeDialog settings={SETTINGS} frame={{ width: 1920, height: 1080 }} slot={null} />
    </main>,
  );
  await act(async (): Promise<void> => {
    fireEvent.click(screen.getByRole("button", { name: "Show at actual size" }));
  });
  return screen.getByRole("alertdialog");
}

it("halves CSS pixels on a 2x display, so one video dot fills one screen dot", () => {
  expect(cssPixels(1920, 2)).toBe(960);
  expect(cssPixels(1920, 1)).toBe(1920);
});

it("draws the frame at its own size and names it", async () => {
  vi.stubGlobal("devicePixelRatio", 2);
  const dialog: HTMLElement = await openDialog();
  expect(screen.getByRole("heading", { name: "Actual size: 1920×1080" }).tagName).toBe("H2");
  expect(dialog.querySelector("svg[viewBox='0 0 1920 1080']")?.getAttribute("style")).toBe("width: 960px;");
});

it("opens scrolled to the captions", async () => {
  vi.stubGlobal("devicePixelRatio", 1);
  const scrollTo = vi.spyOn(HTMLElement.prototype, "scrollTo");
  await openDialog();
  await waitFor((): void => {
    expect(scrollTo.mock.calls.length).toBe(1);
  });
  expect(
    screen.getByRole("region", { name: "Captions at actual size. Scroll with the arrow keys." }).dataset.slot,
  ).toBe(undefined);
  const [x, y] = scrollTo.mock.calls[0] ?? [];
  expect(x).toBe(960);
  expect(typeof y).toBe("number");
  scrollTo.mockRestore();
});

it("closes again", async () => {
  await openDialog();
  await act(async (): Promise<void> => {
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
  });
  await waitFor((): void => {
    expect(screen.queryByRole("alertdialog")).toBe(null);
  });
});

it("explains the icon on hover", async () => {
  render(
    <main>
      <ActualSizeDialog settings={SETTINGS} frame={{ width: 1080, height: 1920 }} slot={null} />
    </main>,
  );
  const icon: HTMLElement = screen.getByRole("button", { name: "Show at actual size" });
  await act(async (): Promise<void> => {
    fireEvent.pointerEnter(icon, { pointerType: "mouse" });
    fireEvent.mouseEnter(icon);
    fireEvent.mouseMove(icon);
  });
  expect(
    (
      await screen.findByText(
        "Opens the captions at 1080×1920, one dot of the video to one dot of your screen.",
      )
    ).dataset.slot,
  ).toBe("tooltip-content");
});
