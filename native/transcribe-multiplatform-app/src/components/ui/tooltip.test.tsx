// Runs with bun: the tooltip explains its trigger, inside the main landmark.
import { cleanup, render, screen } from "@testing-library/preact";
import { afterEach, expect, it } from "vitest";
import { Tooltip, TooltipContent, TooltipTrigger } from "./tooltip.tsx";

afterEach(cleanup);

it("opens inside main with a caller's classes", () => {
  render(
    <main>
      <Tooltip defaultOpen>
        <TooltipTrigger aria-label="Zoom">+</TooltipTrigger>
        <TooltipContent className="w-96">Shows it larger.</TooltipContent>
      </Tooltip>
    </main>,
  );
  const popup: HTMLElement = screen.getByText("Shows it larger.");
  expect(popup.closest("main")?.tagName).toBe("MAIN");
  expect(popup.className).toBe(
    "max-w-[calc(100vw-1rem)] rounded-lg border border-border bg-popover p-3 text-sm text-popover-foreground w-96",
  );
});

it("stays closed until asked", () => {
  render(
    <main>
      <Tooltip>
        <TooltipTrigger aria-label="Zoom">+</TooltipTrigger>
        <TooltipContent>Shows it larger.</TooltipContent>
      </Tooltip>
    </main>,
  );
  expect(screen.queryByText("Shows it larger.")).toBe(null);
  expect(screen.getByRole("button", { name: "Zoom" }).textContent).toBe("+");
});
