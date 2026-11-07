// Runs with bun: shadcn base-nova ScrollArea; its viewport takes keyboard focus while there is more to scroll to (WCAG 2.1.1).
import { ScrollArea as ScrollAreaPrimitive } from "@base-ui/react/scroll-area";
import type { VNode } from "preact";
import { cn, type PrimitiveProps } from "@/styling/cn.ts";

type ScrollOrientation = "horizontal" | "vertical";

const ORIENTATIONS: ScrollOrientation[] = ["horizontal", "vertical"];

export const ScrollArea = ({
  className,
  children,
  ...props
}: PrimitiveProps<ScrollAreaPrimitive.Viewport.Props>): VNode => (
  <ScrollAreaPrimitive.Root
    data-slot="scroll-area"
    className={cn("relative min-h-0 overflow-hidden", className)}
  >
    <ScrollAreaPrimitive.Viewport
      role="region"
      className="size-full overscroll-contain rounded-lg"
      {...props}
    >
      {children}
    </ScrollAreaPrimitive.Viewport>
    {ORIENTATIONS.map(
      (orientation: ScrollOrientation): VNode => (
        <ScrollAreaPrimitive.Scrollbar
          key={orientation}
          orientation={orientation}
          className="flex p-0.5 data-[orientation=horizontal]:h-3 data-[orientation=vertical]:w-3"
        >
          <ScrollAreaPrimitive.Thumb className="rounded-full bg-muted-foreground" />
        </ScrollAreaPrimitive.Scrollbar>
      ),
    )}
    <ScrollAreaPrimitive.Corner />
  </ScrollAreaPrimitive.Root>
);
