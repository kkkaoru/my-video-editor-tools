// Runs with bun: the scroll area holds its content in a named region.
import { cleanup, render, screen } from "@testing-library/preact";
import { afterEach, expect, it } from "vitest";
import { ScrollArea } from "./scroll-area.tsx";

afterEach(cleanup);

it("names its region and takes a caller's classes", () => {
  const { container } = render(
    <ScrollArea aria-label="Picture" className="flex-1">
      Large
    </ScrollArea>,
  );
  expect(screen.getByRole("region", { name: "Picture" }).textContent).toBe("Large");
  expect(container.querySelector("[data-slot=scroll-area]")?.className).toBe(
    "relative min-h-0 overflow-hidden flex-1",
  );
});
