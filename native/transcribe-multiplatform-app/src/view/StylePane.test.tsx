// Runs with bun: every style control reports its change, and the preview follows the settings.
import { invoke } from "@tauri-apps/api/core";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, expect, it, type Mock, vi } from "vitest";
import type { Settings, Snapshot } from "../backend/types.ts";
import { initialState } from "../state/app-state.ts";
import type { AppStore } from "../state/use-app-store.ts";
import { StylePane } from "./StylePane.tsx";

// The edge-aligned thumb stays visibility:hidden until measured and happy-dom measures nothing,
// which also empties its accessible name, so its input is found by the label attribute.
const SLIDER_INPUT: { selector: string } = { selector: "input[type=range]" };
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
    {
      fill: "#333333",
      fill_width: 0,
      outline: "#444444",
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
  placement: {
    anchor: "video_bottom",
    offset_x_percent: 1,
    offset_y_percent: 2,
  },
  language: "auto",
  face_model: "yunet",
  model_dirs: [],
  active_profile: "",
  line_height: 1.448,
  separation_backend: "onnx",
  speaker_count: 0,
  subtitle_format: "fcpxml",
  ui_language: "",
  ui_theme: "system",
};
const SNAPSHOT: Snapshot = {
  version: "1.2.3",
  locale: "en",
  hardware: { is_mac: true, memory_gib: 16, gpu: null },
  backend: "default",
  settings: SETTINGS,
  models: [],
  speaker_plan: null,
  speaker_missing: null,
  models_dir: "/models",
  profiles: [],
};

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn() }));
vi.mock("@tauri-apps/api/webview", () => ({ getCurrentWebview: vi.fn() }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ open: vi.fn(), save: vi.fn() }));

const storeOf = (): AppStore => ({
  state: initialState(SNAPSHOT),
  setState: vi.fn(),
  updateSettings: vi.fn(),
  applySnapshot: vi.fn(),
  replaceSnapshot: vi.fn(),
  dropFiles: vi.fn(),
});

function show(settings: Settings): AppStore {
  const store: AppStore = storeOf();
  render(
    <main>
      <StylePane
        store={store}
        settings={settings}
        profiles={[]}
        faceOptions={[
          { value: "yunet", label: "YuNet", disabled: false },
          { value: "yolo", label: "YOLO", disabled: false },
        ]}
      />
    </main>,
  );
  return store;
}

const lastSaved = (store: AppStore): Settings | undefined =>
  vi.mocked(store.updateSettings).mock.lastCall?.[0];

const descriptionText = (): string | null | undefined => screen.getByText(/Preview caption at/).textContent;

async function pressAndChoose(combobox: string, option: string): Promise<void> {
  await act(async (): Promise<void> => {
    fireEvent.click(screen.getByRole("combobox", { name: combobox }));
  });
  await act(async (): Promise<void> => {
    fireEvent.pointerDown(screen.getByRole("option", { name: option }));
    fireEvent.click(screen.getByRole("option", { name: option }));
  });
}

afterEach(cleanup);

it("moves the captions to another anchor", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.click(screen.getByRole("button", { name: "Above the face" }));
  expect(lastSaved(store)?.placement).toStrictEqual({
    anchor: "face_above",
    offset_x_percent: 1,
    offset_y_percent: 2,
  });
});

it("keeps the anchor when the active choice is pressed again", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.click(screen.getByRole("button", { name: "Bottom of the video" }));
  expect(vi.mocked(store.updateSettings).mock.calls).toStrictEqual([]);
});

it("reports the horizontal fine tuning", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.keyDown(screen.getByLabelText("Fine-tune left and right (percent of width)", SLIDER_INPUT), {
    key: "ArrowRight",
  });
  expect(lastSaved(store)?.placement.offset_x_percent).toBe(1.5);
});

it("reports the vertical fine tuning", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.keyDown(screen.getByLabelText("Fine-tune up and down (percent of height)", SLIDER_INPUT), {
    key: "ArrowLeft",
  });
  expect(lastSaved(store)?.placement.offset_y_percent).toBe(1.5);
});

it("reports the face model", async () => {
  const store: AppStore = show(SETTINGS);
  await pressAndChoose("Face detection model", "YOLO");
  expect(lastSaved(store)?.face_model).toBe("yolo");
});

it("reports the spoken language", async () => {
  const store: AppStore = show(SETTINGS);
  await pressAndChoose("Spoken language", "日本語");
  expect(lastSaved(store)?.language).toBe("ja");
});

it("converts the text size to a ratio", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.keyDown(screen.getByLabelText("Text size (percent of the short edge)", SLIDER_INPUT), {
    key: "ArrowRight",
  });
  expect(lastSaved(store)?.font_ratio).toBeCloseTo(0.052);
});

it("converts the caption width to a ratio", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.input(screen.getByRole("spinbutton", { name: "Longest line (percent of the width)" }), {
    target: { value: "50" },
  });
  expect(lastSaved(store)?.width_ratio).toBe(0.5);
});

it("reports the line spacing as it is", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.keyDown(screen.getByLabelText("Line spacing (times the text size)", SLIDER_INPUT), {
    key: "ArrowRight",
  });
  expect(lastSaved(store)?.line_height).toBeCloseTo(1.449);
});

it("reports the distance between speakers' rows", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.keyDown(
    screen.getByLabelText("Space between speakers' rows (times the text size)", SLIDER_INPUT),
    { key: "ArrowRight" },
  );
  expect(lastSaved(store)?.row_spacing).toBeCloseTo(1.5);
});

it("turns the shared left edge off and on", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.click(screen.getByRole("button", { name: "Centre" }));
  expect(lastSaved(store)?.rows_share_left).toBe(false);
  cleanup();
  const again: AppStore = show({ ...SETTINGS, rows_share_left: false });
  fireEvent.click(screen.getByRole("button", { name: "Align" }));
  expect(lastSaved(again)?.rows_share_left).toBe(true);
});

it("previews three rows for several speakers and one for a single speaker", () => {
  show({ ...SETTINGS, speaker_count: 3 });
  const rows = (): number => document.querySelectorAll('[data-slot="caption-preview"] svg text').length;
  const several: number = rows();
  cleanup();
  show({ ...SETTINGS, speaker_count: 1 });
  expect(rows()).toBeLessThan(several);
});

it("describes the preview in the landscape frame by default", () => {
  show(SETTINGS);
  expect(descriptionText()).toBe(
    "Preview caption at 51% across and 83% down the 1920×1080 frame. Text size at this resolution: 54 px.",
  );
});

it("shows the vertical frame narrower", () => {
  show(SETTINGS);
  fireEvent.click(screen.getByRole("button", { name: "Vertical 1080×1920" }));
  expect(descriptionText()).toBe(
    "Preview caption at 51% across and 81% down the Vertical 1080×1920 frame. Text size at this resolution: 54 px.",
  );
});

it("shows the 4K frame", () => {
  show(SETTINGS);
  fireEvent.click(screen.getByRole("button", { name: "4K" }));
  expect(descriptionText()).toBe(
    "Preview caption at 51% across and 75% down the 4K frame. Text size at this resolution: 108 px.",
  );
});

it("draws a face only for the face anchors", () => {
  expect(
    render(
      <StylePane
        store={storeOf()}
        settings={{ ...SETTINGS, placement: { ...SETTINGS.placement, anchor: "face_below" } }}
        profiles={[]}
        faceOptions={[]}
      />,
    ).container.querySelectorAll("ellipse").length,
  ).toBe(2);
  cleanup();
  expect(
    render(
      <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
    ).container.querySelectorAll("ellipse").length,
  ).toBe(0);
});

it("draws the sample with the first speaker's colours at its place in the frame", () => {
  const { container } = render(
    <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  expect(container.querySelector('[data-slot="caption-fill"]')?.getAttribute("fill")).toBe("#111111");
  expect(Number.parseFloat(container.querySelector("text")?.getAttribute("x") ?? "")).toBeCloseTo(979.2);
});

it("still draws the sample with an empty palette", () => {
  show({ ...SETTINGS, palette: [] });
  expect(descriptionText()).toBe(
    "Preview caption at 51% across and 83% down the 1920×1080 frame. Text size at this resolution: 54 px.",
  );
  expect(screen.queryByRole("button", { name: "Remove a speaker" })).toBe(null);
});

it("draws the preview and the colour samples in the chosen font", () => {
  const { container } = render(
    <StylePane
      store={storeOf()}
      settings={{ ...SETTINGS, font_family: "Hiragino Sans" }}
      profiles={[]}
      faceOptions={[]}
    />,
  );
  expect(
    new Set(
      Array.from(container.querySelectorAll("g[font-family]")).map((group: Element) =>
        group.getAttribute("font-family"),
      ),
    ),
  ).toStrictEqual(new Set(['"Hiragino Sans", "Noto Sans JP", "Hiragino Sans", "Yu Gothic UI", sans-serif']));
});

it("saves the chosen font family", async () => {
  vi.mocked(invoke).mockResolvedValue(["Arial"]);
  const store: AppStore = show(SETTINGS);
  await act(async (): Promise<void> => {
    fireEvent.click(screen.getByRole("combobox", { name: "Font family" }));
  });
  await act(async (): Promise<void> => {
    fireEvent.click(screen.getByRole("option", { name: "Arial" }));
  });
  expect(lastSaved(store)?.font_family).toBe("Arial");
});

it("reports a font list that cannot be read", async () => {
  vi.mocked(invoke).mockRejectedValue(new Error("no fonts"));
  const store: AppStore = show(SETTINGS);
  await act(async (): Promise<void> => {
    fireEvent.click(screen.getByRole("combobox", { name: "Font family" }));
  });
  expect(vi.mocked(store.setState).mock.calls[0]?.[0](initialState(SNAPSHOT)).loadError).toStrictEqual({
    code: "internal",
    detail: "Error: no fonts",
  });
});

it("draws the person as a bust only for the face anchors", () => {
  const { container, rerender } = render(
    <StylePane
      store={storeOf()}
      settings={{ ...SETTINGS, placement: { ...SETTINGS.placement, anchor: "face_above" } }}
      profiles={[]}
      faceOptions={[]}
    />,
  );
  expect(container.querySelectorAll('[data-slot="face-silhouette"]').length).toBe(1);
  rerender(<StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />);
  expect(container.querySelectorAll('[data-slot="face-silhouette"]').length).toBe(0);
});

it("hides the decorative preview from assistive technology, and describes it in text", () => {
  const { container } = render(
    <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  expect(container.querySelector('[data-slot="caption-preview"] svg')?.getAttribute("aria-hidden")).toBe(
    "true",
  );
});

it("redraws the preview at once when a value changes", () => {
  const { container, rerender } = render(
    <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  const before: string | null | undefined =
    container.querySelector("g[font-size]")?.getAttribute("font-size") ?? null;
  rerender(
    <StylePane
      store={storeOf()}
      settings={{ ...SETTINGS, font_ratio: 0.1 }}
      profiles={[]}
      faceOptions={[]}
    />,
  );
  expect(before === container.querySelector("g[font-size]")?.getAttribute("font-size")).toBe(false);
});

it("puts the preview before the controls, so a narrow window shows it on top", () => {
  const { container } = render(
    <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  const preview: Element | null = container.querySelector('[data-slot="caption-preview"]');
  const firstSlider: Element | null = container.querySelector('[data-slot="slider"]');
  expect(
    preview !== null && firstSlider !== null
      ? preview.compareDocumentPosition(firstSlider) & Node.DOCUMENT_POSITION_FOLLOWING
      : 0,
  ).toBe(4);
});

it("saves the left and right safe zones", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.input(screen.getByRole("spinbutton", { name: "Left safe zone (percent of width)" }), {
    target: { value: "12" },
  });
  expect(lastSaved(store)?.safe_left_percent).toBe(12);
  fireEvent.input(screen.getByRole("spinbutton", { name: "Right safe zone (percent of width)" }), {
    target: { value: "7.5" },
  });
  expect(lastSaved(store)?.safe_right_percent).toBe(7.5);
});

it("saves the top and bottom safe zones", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.input(screen.getByRole("spinbutton", { name: "Top safe zone (percent of height)" }), {
    target: { value: "10" },
  });
  expect(lastSaved(store)?.safe_top_percent).toBe(10);
  fireEvent.input(screen.getByRole("spinbutton", { name: "Bottom safe zone (percent of height)" }), {
    target: { value: "20" },
  });
  expect(lastSaved(store)?.safe_bottom_percent).toBe(20);
});

it("marks both safe zones on the preview", () => {
  const { container } = render(
    <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  expect(container.querySelectorAll('[data-slot="safe-zone"]').length).toBe(2);
});

it("draws nothing for a safe zone of no width", () => {
  const settings: Settings = {
    ...SETTINGS,
    safe_left_percent: 0,
    safe_right_percent: 5,
  };
  const { container } = render(
    <StylePane store={storeOf()} settings={settings} profiles={[]} faceOptions={[]} />,
  );
  expect(container.querySelectorAll('[data-slot="safe-zone"]').length).toBe(1);
});

it("previews the speaker being edited", () => {
  const { container } = render(
    <StylePane store={storeOf()} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  const previewFill = (): string | null | undefined =>
    container.querySelector('[data-slot="caption-preview"] [data-slot="caption-fill"]')?.getAttribute("fill");
  expect(previewFill()).toBe("#111111");
  fireEvent.click(screen.getByRole("button", { name: "Speaker 2" }));
  expect(previewFill()).toBe("#333333");
  fireEvent.click(screen.getByRole("button", { name: "Speaker 2" }));
  expect(previewFill()).toBe("#111111");
});

it("saves a speaker's change", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.input(
    screen.getByRole("spinbutton", { name: "Speaker 1: Fill thickness (percent of the text size)" }),
    {
      target: { value: "2" },
    },
  );
  expect(lastSaved(store)?.palette[0]?.fill_width).toBe(0.02);
});

it("previews speaker 1 when the row open has gone", () => {
  const store: AppStore = storeOf();
  const { container, rerender } = render(
    <StylePane store={store} settings={SETTINGS} profiles={[]} faceOptions={[]} />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Speaker 2" }));
  rerender(
    <StylePane
      store={store}
      settings={{ ...SETTINGS, palette: SETTINGS.palette.slice(0, 1) }}
      profiles={[]}
      faceOptions={[]}
    />,
  );
  expect(
    container.querySelector('[data-slot="caption-preview"] [data-slot="caption-fill"]')?.getAttribute("fill"),
  ).toBe(SETTINGS.palette[0]?.fill);
});

it("sets the plate's colour and opacity for the whole video", () => {
  const store: AppStore = show(SETTINGS);
  fireEvent.click(screen.getByRole("button", { name: /^Plate colour: / }));
  fireEvent.click(screen.getByRole("button", { name: "White" }));
  expect(store.updateSettings).toHaveBeenLastCalledWith({
    ...SETTINGS,
    backing: { ...SETTINGS.backing, color: "#FFFFFF" },
  });
  // Both the slider and the number box carry the label; the number box is the one that takes a typed value.
  const opacity: HTMLElement | undefined = screen
    .getAllByLabelText("Plate opacity")
    .find((field: HTMLElement): boolean => field.getAttribute("type") === "number");
  fireEvent.input(opacity as HTMLElement, { target: { value: "70" } });
  expect(store.updateSettings).toHaveBeenLastCalledWith({
    ...SETTINGS,
    backing: { ...SETTINGS.backing, opacity: 0.7 },
  });
});

it("draws the plate behind the sample once the plate is on", () => {
  const { container } = render(
    <StylePane
      store={storeOf()}
      settings={{ ...SETTINGS, backing: { enabled: true, color: "#000000", opacity: 0.5 } }}
      profiles={[]}
      faceOptions={[]}
    />,
  );
  expect(container.querySelector('[data-slot="backing"]')?.getAttribute("fill")).toBe("#000000");
});

it("turns the whole video's plate on and off", () => {
  const store: AppStore = show(SETTINGS);
  // The speaker rows offer the same words, so click until the video-wide plate is the one that changed.
  const updates: Mock = vi.mocked(store.updateSettings);
  for (const button of screen.getAllByRole("button", { name: "On" })) {
    fireEvent.click(button);
    if (updates.mock.lastCall?.[0]?.backing?.enabled === true) {
      break;
    }
  }
  expect(updates.mock.lastCall?.[0]?.backing?.enabled).toBe(true);
});
