// Runs with bun: drives every UI state through WCAG AAA checks in real browser engines.

import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import type { LicenseList } from "../../src/backend/licenses.ts";
import { languageFor } from "../../src/i18n/language.ts";
import {
  COLOR_SCHEMES,
  INTERACTION_LOCALES,
  LOCALES,
  NARROW_VIEWPORT,
  UI_STATES,
  type UiState,
} from "./fixtures.ts";

interface Measurement {
  label: string;
  width: number;
  height: number;
}

interface FocusReport {
  label: string;
  outlineWidth: number;
  contrast: number;
}

const WCAG_TAGS: string[] = [
  "wcag2a",
  "wcag2aa",
  "wcag2aaa",
  "wcag21a",
  "wcag21aa",
  "wcag22aa",
  "best-practice",
];
const MINIMUM_TARGET_PX: number = 44;
const MINIMUM_FOCUS_WIDTH_PX: number = 2;
const MINIMUM_FOCUS_CONTRAST: number = 3;
const MINIMUM_LINE_HEIGHT_RATIO: number = 1.5;
const MAXIMUM_LINE_EM: number = 40;
const INTERACTIVE_SELECTOR: string =
  'button, [role="tab"], [role="slider"], [role="option"], [role="combobox"], input:not([type="hidden"]), select, a[href]';
const TAB_LIMIT: number = 120;
/** Base UI gives this hidden focus-trap edge role="button" only under WebKit, on purpose, for VoiceOver's cursor. */
const LIBRARY_FOCUS_GUARD: string = "[data-base-ui-focus-guard]";

/** In page order: the face and language selects, then the font list. */
const COMBOBOX_ORDER: string[] = ["open-face-select", "open-language-select", "open-font-list"];
/** Each profile row has overwrite then delete; with no profiles, the first trigger is the models reset. */
const DIALOG_BUTTONS: ReadonlyMap<string, number> = new Map([
  ["open-overwrite-dialog", 0],
  ["open-delete-dialog", 1],
  ["open-reset-dialog", 0],
  ["open-reset-look-dialog", 0],
  ["open-reset-look-profile-dialog", 4],
]);
const DIALOG_TRIGGER: string = 'button[aria-haspopup="dialog"]';
const DROPPED_PATHS: ReadonlyMap<string, string[]> = new Map([
  ["drop-video", ["/a.mp4"]],
  ["drop-subtitles", ["/a.ttml"]],
  ["drop-other", ["/a.txt"]],
]);

async function showState(page: Page, state: UiState, locale: string): Promise<void> {
  await page.addInitScript({ path: "tests/a11y/tauri-mock.js" });
  await page.addInitScript(
    (snapshot: UiState["snapshot"]): void => {
      Object.assign(window, { __FIXTURE_SNAPSHOT__: snapshot });
    },
    { ...state.snapshot, locale },
  );
  await page.addInitScript((updater: UiState["updater"]): void => {
    Object.assign(window, { __FIXTURE_UPDATER__: updater });
  }, state.updater);
  await page.goto("/");
  await page.getByRole("tablist").waitFor();
  await page.evaluate(
    ({ jobEvents, downloadEvents }: Pick<UiState, "jobEvents" | "downloadEvents">): void => {
      const emit = Reflect.get(window, "__emitTauri");
      jobEvents.forEach((event): void => {
        emit("job", event);
      });
      downloadEvents.forEach((event): void => {
        emit("download", event);
      });
    },
    { jobEvents: state.jobEvents, downloadEvents: state.downloadEvents },
  );
  await page.getByRole("tab").nth(["jobs", "style", "models", "help", "settings"].indexOf(state.tab)).click();
  await applySteps(page, state, locale);
  // A tooltip is only there while the pointer is on its trigger.
  if (!state.steps.includes("hover-actual-size")) {
    await page.mouse.move(0, 0);
  }
}

async function chooseToggle(page: Page, groupName: string, index: number): Promise<void> {
  await page.getByRole("group", { name: groupName, exact: true }).getByRole("button").nth(index).click();
}

async function applySteps(page: Page, state: UiState, locale: string): Promise<void> {
  const { messages } = languageFor(locale);
  if (state.anchor !== null) {
    await chooseToggle(
      page,
      messages.positionLabel,
      ["face_above", "face_below", "video_top", "video_bottom"].indexOf(state.anchor),
    );
  }
  if (state.frame !== null) {
    await chooseToggle(
      page,
      messages.previewFrameLabel,
      ["landscape", "vertical", "uhd"].indexOf(state.frame),
    );
  }
  await state.steps.reduce(async (previous: Promise<void>, step: string): Promise<void> => {
    await previous;
    await applyStep(page, step);
  }, Promise.resolve());
}

const SHORT_LICENSES: LicenseList = {
  entries: [
    {
      name: "with-a-text",
      version: "1.0.0",
      license: "MIT OR Apache-2.0",
      url: "https://example.com/a",
      text: 0,
    },
    { name: "without-a-text", version: "0.3.0", license: "MIT", url: "", text: null },
    { name: "with-no-license-declared", version: "2.0.0", license: "", url: "", text: null },
  ],
  texts: ["Permission is hereby granted, free of charge, to any person obtaining a copy of this software."],
};

async function applyStep(page: Page, step: string): Promise<void> {
  if (step === "hover-drop") {
    await page.evaluate((): void =>
      Reflect.get(window, "__emitTauri")("tauri://drag-enter", {
        paths: ["/a.mp4"],
        position: { x: 1, y: 1 },
      }),
    );
    return;
  }
  const dropped: string[] | undefined = DROPPED_PATHS.get(step);
  if (dropped !== undefined) {
    await page.evaluate(
      (paths: string[]): void =>
        Reflect.get(window, "__emitTauri")("tauri://drag-drop", { paths, position: { x: 1, y: 1 } }),
      dropped,
    );
    return;
  }
  if (step === "open-license-row") {
    await page.getByRole("alertdialog").getByRole("listitem").getByRole("button").first().click();
    return;
  }
  // Kept-mounted panels stay in the DOM; only the open one may be exposed to assistive technology.
  await expect(page.getByRole("tabpanel")).toHaveCount(1);
  const panel = page.getByRole("tabpanel");
  const dialogButton: number | undefined = DIALOG_BUTTONS.get(step);
  if (dialogButton !== undefined) {
    await panel.locator(DIALOG_TRIGGER).nth(dialogButton).click();
    await page.getByRole("alertdialog").waitFor();
    return;
  }
  if (step === "open-second-speaker") {
    await panel.locator('[data-slot="accordion-trigger"]').nth(1).click();
    await panel.locator('[data-slot="accordion-panel"]').waitFor();
    return;
  }
  if (step === "open-color-picker") {
    await panel.locator('[data-slot="color-swatch"]').nth(2).click();
    await page.getByRole("dialog").waitFor();
    return;
  }
  if (step === "press-update-check") {
    await panel.locator('[data-slot="update-check"] button').click();
    await panel.locator('[data-slot="update-check"] button:enabled').waitFor();
    return;
  }
  if (step === "press-update-install") {
    await page.locator('[data-slot="update-offer"] button').click();
    await page
      .locator('[data-slot="update-offer"] [role="status"], [data-slot="update-offer"] [role="alert"]')
      .waitFor();
    return;
  }
  if (step === "open-settings-language") {
    await panel.getByRole("combobox").first().click();
    await page.getByRole("listbox").waitFor();
    return;
  }
  if (step === "open-speaker-help") {
    await panel.locator(DIALOG_TRIGGER).click();
    await page.getByRole("dialog").waitFor();
    return;
  }
  // The Jobs tab has the speaker count first and the format second; the speaker count has its own help step.
  if (step === "open-actual-size") {
    await panel.locator('[data-slot="tooltip-trigger"]').click();
    await page.getByRole("alertdialog").waitFor();
    return;
  }
  if (step === "hover-actual-size") {
    await panel.locator('[data-slot="tooltip-trigger"]').hover();
    await page.getByRole("tooltip").waitFor();
    return;
  }
  if (step === "open-licenses") {
    // A short list: the checks walk every row, and the generated one has hundreds.
    await page.route("**/licenses.js", (route) =>
      route.fulfill({
        contentType: "text/javascript",
        body: `export default ${JSON.stringify(SHORT_LICENSES)};`,
      }),
    );
    await panel.getByRole("button").last().click();
    const dialog = page.getByRole("alertdialog");
    await dialog.getByRole("listitem").first().waitFor();
    return;
  }
  if (step === "open-speaker-count") {
    await panel.getByRole("combobox").first().click();
    await page.getByRole("listbox").waitFor();
    return;
  }
  const comboboxIndex: number = step === "open-subtitle-format" ? 1 : COMBOBOX_ORDER.indexOf(step);
  await panel.getByRole("combobox").nth(comboboxIndex).click();
  await page.getByRole("listbox").waitFor();
}

const smallTargets = (page: Page): Promise<Measurement[]> =>
  page.$$eval(
    INTERACTIVE_SELECTOR,
    (elements: Element[], minimum: number): Measurement[] =>
      elements
        // Base UI's visually hidden range input sits inside the 44 px thumb, which is the real target.
        .map(
          (element: Element): Element =>
            element.closest("[data-base-ui-slider-thumb], [data-index]") ?? element,
        )
        .map((element: Element): Measurement => {
          const { width, height } = element.getBoundingClientRect();
          return { label: element.outerHTML.slice(0, 120), width, height };
        })
        .filter(
          ({ width, height }: Measurement): boolean =>
            width > 1 && height > 1 && (width < minimum || height < minimum),
        ),
    MINIMUM_TARGET_PX,
  );

const unreadableText = (page: Page): Promise<string[]> =>
  page.$$eval(
    "p, li",
    (elements: Element[], ratio: number): string[] =>
      elements
        .filter((element: Element): boolean => {
          const style: CSSStyleDeclaration = getComputedStyle(element);
          return (
            Number.parseFloat(style.lineHeight) / Number.parseFloat(style.fontSize) < ratio ||
            style.textAlign === "justify"
          );
        })
        .map((element: Element): string => element.outerHTML.slice(0, 120)),
    MINIMUM_LINE_HEIGHT_RATIO,
  );

const focusReport = (page: Page): Promise<FocusReport> =>
  page.evaluate((): FocusReport => {
    const parse = (color: string): number[] => (color.match(/[\d.]+/g) ?? []).map(Number);
    const luminance = ([red, green, blue]: number[]): number => {
      const linear = (channel: number | undefined): number => {
        const value: number = (channel ?? 0) / 255;
        return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue);
    };
    const opaqueBackground = (start: Element | null): string => {
      const color: string = start === null ? "rgb(255,255,255)" : getComputedStyle(start).backgroundColor;
      const transparent: boolean =
        color === "rgba(0, 0, 0, 0)" || color === "transparent" || color.endsWith(" / 0)");
      return transparent && start !== null ? opaqueBackground(start.parentElement) : color;
    };
    const withOutline = (start: Element | null): Element | null => {
      if (start === null) {
        return null;
      }
      return getComputedStyle(start).outlineStyle === "none" ? withOutline(start.parentElement) : start;
    };
    const active: Element | null = document.activeElement;
    const ringOwner: Element | null = withOutline(active);
    if (ringOwner === null) {
      return { label: active?.outerHTML.slice(0, 120) ?? "nothing", outlineWidth: 0, contrast: 0 };
    }
    const style: CSSStyleDeclaration = getComputedStyle(ringOwner);
    const first: number = luminance(parse(style.outlineColor));
    const second: number = luminance(parse(opaqueBackground(ringOwner.parentElement)));
    return {
      label: active?.outerHTML.slice(0, 120) ?? "nothing",
      outlineWidth: Number.parseFloat(style.outlineWidth),
      contrast: (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05),
    };
  });

/** Tabs through the page until focus returns to the start, returning a report per stop. */
async function tabStops(page: Page, seen: FocusReport[], remaining: number): Promise<FocusReport[]> {
  await page.keyboard.press("Tab");
  const report: FocusReport = await focusReport(page);
  const finished: boolean = remaining === 0 || report.label.startsWith("<body") || report.label === "nothing";
  return finished ? seen : tabStops(page, [...seen, report], remaining - 1);
}

const failingFocus = (reports: FocusReport[]): FocusReport[] =>
  reports.filter(
    ({ outlineWidth, contrast }: FocusReport): boolean =>
      outlineWidth < MINIMUM_FOCUS_WIDTH_PX || contrast < MINIMUM_FOCUS_CONTRAST,
  );

async function hoverViolations(page: Page): Promise<string[]> {
  // Behind an open alert dialog the page is inert: nothing there can be hovered, or used at all.
  // An open colour picker stays until it is answered and may cover what is under it; other states sweep that.
  const dialog = page.locator('[role="alertdialog"], [data-slot="color-picker"]');
  const scope = (await dialog.count()) > 0 ? dialog : page.locator("body");
  const buttons = await scope
    // A disabled button takes no pointer, so it has no hover state to check.
    .locator('button:enabled:visible, [role="tab"]:visible, [role="combobox"]:visible')
    .all();
  const found: string[][] = [];
  await buttons.reduce(async (previous: Promise<void>, button): Promise<void> => {
    await previous;
    await button.hover();
    const { violations } = await new AxeBuilder({ page }).withRules(["color-contrast-enhanced"]).analyze();
    found.push(violations.flatMap((violation) => violation.nodes.map((node) => node.html.slice(0, 120))));
  }, Promise.resolve());
  return found.flat();
}

const contrastUndecided = (incomplete: { id: string; nodes: { html: string }[] }[]): string[] =>
  incomplete
    .filter(({ id }: { id: string }): boolean => id === "color-contrast-enhanced")
    .flatMap(({ nodes }: { nodes: { html: string }[] }): string[] =>
      nodes.map(({ html }: { html: string }): string => html.slice(0, 160)),
    );

test("the sweep detects a low-contrast text, a small target and a missing focus ring", async ({
  page,
}): Promise<void> => {
  const state: UiState | undefined = UI_STATES.find(({ name }: UiState): boolean => name === "jobs empty");
  if (state === undefined) {
    throw new Error("the jobs empty state is missing");
  }
  await showState(page, state, "en");
  await page.evaluate((): void => {
    const host: Element | null = document.querySelector("main");
    const faint: HTMLElement = document.createElement("p");
    faint.textContent = "Barely readable";
    faint.style.color = "#767676";
    faint.style.background = "#ffffff";
    const tiny: HTMLElement = document.createElement("button");
    tiny.textContent = "x";
    tiny.style.cssText = "width:20px;height:20px;padding:0;min-width:0;min-height:0;outline:none !important";
    host?.append(faint, tiny);
    tiny.focus();
  });
  const axe = await new AxeBuilder({ page }).exclude(LIBRARY_FOCUS_GUARD).withTags(WCAG_TAGS).analyze();
  expect(
    axe.violations.map(({ id }) => id).filter((id: string): boolean => id === "color-contrast-enhanced"),
  ).toStrictEqual(["color-contrast-enhanced"]);
  expect((await smallTargets(page)).length).toBe(1);
  expect((await focusReport(page)).outlineWidth).toBe(0);
});

test("the speaker count help does not cover the control it explains", async ({ page }): Promise<void> => {
  const state: UiState | undefined = UI_STATES.find(({ name }: UiState): boolean => name === "jobs empty");
  if (state === undefined) {
    throw new Error("the jobs empty state is missing");
  }
  await showState(page, state, "en");
  const panel = page.getByRole("tabpanel");
  await panel.locator(DIALOG_TRIGGER).hover();
  await page.getByRole("dialog").waitFor();
  await panel.getByRole("combobox").first().hover({ timeout: 2000 });
  await panel.locator(DIALOG_TRIGGER).hover();
  await page.getByRole("dialog").waitFor();
  await panel.getByRole("combobox").nth(1).hover({ timeout: 2000 });
});

const popupsOffScreen = (page: Page): Promise<string[]> =>
  page.$$eval(
    '[data-slot="popover-content"], [data-slot="select-content"], [data-slot="combobox-content"], [data-slot="alert-dialog-content"]',
    (elements: Element[]): string[] =>
      elements
        .filter((element: Element): boolean => {
          const { left, right } = element.getBoundingClientRect();
          return left < 0 || right > window.innerWidth;
        })
        .map((element: Element): string => element.outerHTML.slice(0, 120)),
  );

/** WCAG 2.4.12: a control keyboard focus lands on must not sit under the sticky preview. */
async function focusObscuredByPreview(page: Page, seen: string[], remaining: number): Promise<string[]> {
  await page.keyboard.press("Tab");
  const report = await page.evaluate((): { done: boolean; hidden: string | null } => {
    const active: Element | null = document.activeElement;
    if (active === null || active === document.body) {
      return { done: true, hidden: null };
    }
    const preview: Element | null = document.querySelector('[data-slot="caption-preview"]');
    const target: Element = active.closest("[data-index]") ?? active;
    const { top, bottom } = target.getBoundingClientRect();
    const edge: number = preview?.getBoundingClientRect().bottom ?? 0;
    const overlaps: boolean = top < edge && bottom <= edge && bottom > 0;
    return { done: false, hidden: overlaps ? active.outerHTML.slice(0, 120) : null };
  });
  const next: string[] = report.hidden === null ? seen : [...seen, report.hidden];
  return report.done || remaining === 0 ? next : focusObscuredByPreview(page, next, remaining - 1);
}

test("the preview stays in view and never hides the focused control in a narrow window", async ({
  page,
}): Promise<void> => {
  const state: UiState | undefined = UI_STATES.find(
    ({ name }: UiState): boolean => name === "style with profiles",
  );
  if (state === undefined) {
    throw new Error("the style state is missing");
  }
  await page.setViewportSize(NARROW_VIEWPORT);
  await showState(page, state, "en");
  await page.getByRole("spinbutton").last().scrollIntoViewIfNeeded();
  const preview = page.locator('[data-slot="caption-preview"]').first();
  const box = await preview.boundingBox();
  expect(box?.y).toBe(0);
  expect(box?.height ?? 0).toBeLessThanOrEqual(NARROW_VIEWPORT.height / 3);
  await page.getByRole("tab").nth(1).focus();
  expect(await focusObscuredByPreview(page, [], TAB_LIMIT)).toStrictEqual([]);
});

test("the preview stays beside the controls in a wide window", async ({ page }): Promise<void> => {
  const state: UiState | undefined = UI_STATES.find(
    ({ name }: UiState): boolean => name === "style with profiles",
  );
  if (state === undefined) {
    throw new Error("the style state is missing");
  }
  await showState(page, state, "en");
  await page.getByRole("spinbutton").last().scrollIntoViewIfNeeded();
  const box = await page.locator('[data-slot="caption-preview"]').first().boundingBox();
  expect(box?.y ?? -1).toBeGreaterThanOrEqual(0);
  expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(page.viewportSize()?.height ?? 0);
});

const brokenSpeakerNames = (page: Page): Promise<string[]> =>
  page.$$eval('[data-slot="speaker-name"]', (elements: Element[]): string[] =>
    elements
      .filter((element: Element): boolean => {
        const { fontSize } = getComputedStyle(element);
        return element.getClientRects().length > 1 || element.clientHeight > 2 * Number.parseFloat(fontSize);
      })
      .map((element: Element): string => element.textContent ?? ""),
  );

/** WCAG 1.4.8: at most 80 Latin characters a line, or 40 CJK; 40 em holds either. */
const overlongLines = (page: Page): Promise<string[]> =>
  page
    .getByRole("tabpanel")
    .locator("p, li")
    .evaluateAll(
      (elements: Element[], limit: number): string[] =>
        elements
          .filter(
            (element: Element): boolean =>
              element.getBoundingClientRect().width / Number.parseFloat(getComputedStyle(element).fontSize) >
              limit,
          )
          .map((element: Element): string => element.textContent ?? ""),
      MAXIMUM_LINE_EM,
    );

LOCALES.forEach((locale: string): void => {
  test(`help text keeps a readable line length, and the version stays in its tab / ${locale}`, async ({
    page,
  }): Promise<void> => {
    const state: UiState | undefined = UI_STATES.find(({ name }: UiState): boolean => name === "help");
    if (state === undefined) {
      throw new Error("the help state is missing");
    }
    await showState(page, state, locale);
    expect(await overlongLines(page)).toStrictEqual([]);
    await page.getByRole("tab").nth(4).click();
    const version = page.getByRole("tabpanel").locator("p").first();
    await expect(version).toHaveText(
      languageFor(locale).messages.help.version.replace("{version}", state.snapshot.version),
    );
    await page.getByRole("tab").nth(0).click();
    await expect(page.getByText(state.snapshot.version)).toBeHidden();
  });
});

LOCALES.forEach((locale: string): void => {
  test(`speaker names stay on one line / ${locale}`, async ({ page }): Promise<void> => {
    const state: UiState | undefined = UI_STATES.find(
      ({ name }: UiState): boolean => name === "style with profiles",
    );
    if (state === undefined) {
      throw new Error("the profile state is missing");
    }
    await showState(page, state, locale);
    expect(await brokenSpeakerNames(page)).toStrictEqual([]);
    await page.setViewportSize(NARROW_VIEWPORT);
    expect(await brokenSpeakerNames(page)).toStrictEqual([]);
  });
});

COLOR_SCHEMES.forEach((colorScheme: "light" | "dark"): void => {
  LOCALES.forEach((locale: string): void => {
    UI_STATES.forEach((state: UiState): void => {
      test(`${state.name} / ${locale} / ${colorScheme}`, async ({ page }): Promise<void> => {
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        await showState(page, state, locale);
        const axe = await new AxeBuilder({ page }).exclude(LIBRARY_FOCUS_GUARD).withTags(WCAG_TAGS).analyze();
        expect(
          axe.violations.map(
            ({ id, nodes }) => `${id}: ${nodes.map((node) => node.html.slice(0, 160)).join(" | ")}`,
          ),
        ).toStrictEqual([]);
        expect(contrastUndecided(axe.incomplete)).toStrictEqual([]);
        expect(await smallTargets(page)).toStrictEqual([]);
        expect(await unreadableText(page)).toStrictEqual([]);
        expect(await page.evaluate((): number => document.getAnimations().length)).toBe(0);
        if (INTERACTION_LOCALES.has(locale)) {
          expect(failingFocus(await tabStops(page, [], TAB_LIMIT))).toStrictEqual([]);
          expect(await hoverViolations(page)).toStrictEqual([]);
        }
        await page.setViewportSize(NARROW_VIEWPORT);
        // An open popup is repositioned just after the resize.
        await expect
          .poll(() => page.evaluate((): boolean => document.documentElement.scrollWidth <= window.innerWidth))
          .toBe(true);
        // A fixed popup is outside the page's scroll width, so its own edges are checked as well.
        await expect.poll(() => popupsOffScreen(page)).toStrictEqual([]);
      });
    });
  });
});
