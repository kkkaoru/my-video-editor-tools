// Runs with bun: shadcn base-nova Tooltip, kept inside <main> (WCAG 1.3.6); hover or focus shows it, Escape hides it (WCAG 1.4.13).
import { Tooltip as TooltipPrimitive } from "@base-ui/react/tooltip";
import type { VNode } from "preact";
import { cn, type PrimitiveProps } from "@/styling/cn.ts";
import { MAIN_LANDMARK } from "./select.tsx";

const TOOLTIP_DELAY_MS: number = 200;

export const Tooltip = TooltipPrimitive.Root;

export const TooltipTrigger = (props: PrimitiveProps<TooltipPrimitive.Trigger.Props>): VNode => (
  <TooltipPrimitive.Trigger data-slot="tooltip-trigger" delay={TOOLTIP_DELAY_MS} {...props} />
);

export const TooltipContent = ({
  className,
  ...props
}: PrimitiveProps<TooltipPrimitive.Popup.Props>): VNode => (
  <TooltipPrimitive.Portal container={MAIN_LANDMARK}>
    <TooltipPrimitive.Positioner
      positionMethod="fixed"
      side="bottom"
      align="end"
      sideOffset={4}
      collisionPadding={8}
      className="isolate z-50"
    >
      <TooltipPrimitive.Popup
        data-slot="tooltip-content"
        role="tooltip"
        className={cn(
          "w-72 max-w-[calc(100vw-1rem)] rounded-lg border border-border bg-popover p-3 text-sm text-popover-foreground",
          className,
        )}
        {...props}
      />
    </TooltipPrimitive.Positioner>
  </TooltipPrimitive.Portal>
);
