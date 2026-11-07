// Runs with bun: the captions at the video's own resolution, one dot of video to one dot of the screen.
import { MaximizeIcon } from "lucide-preact";
import type { VNode } from "preact";
import {
  AlertDialog,
  AlertDialogClose,
  AlertDialogContent,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog.tsx";
import { Button } from "@/components/ui/button.tsx";
import { ScrollArea } from "@/components/ui/scroll-area.tsx";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip.tsx";
import type { Settings } from "../backend/types.ts";
import { format, type Messages } from "../i18n/messages.ts";
import { useMessages } from "../i18n/use-messages.ts";
import { type FrameSize, type PreviewLayout, previewLayout } from "../layout/preview-layout.ts";
import { CaptionPicture } from "./CaptionPicture.tsx";

export interface ActualSizeDialogProps {
  settings: Settings;
  frame: FrameSize;
  /** The speaker row being edited. */
  slot: number | null;
}

interface CaptionPoint {
  x: number;
  y: number;
}

const HALF: number = 2;
const VIEWPORT: string = "[role=region]";

/** CSS pixels for one video dot per screen dot: half as many on a 2x display. */
export const cssPixels = (videoPixels: number, devicePixelRatio: number): number =>
  videoPixels / devicePixelRatio;

/** A frame larger than the window would otherwise open on an empty corner, away from the captions. */
const showCaption = ({ x, y }: CaptionPoint, area: Element | null): void =>
  area?.scrollTo(
    cssPixels(x, devicePixelRatio) - area.clientWidth / HALF,
    cssPixels(y, devicePixelRatio) - area.clientHeight / HALF,
  );

export function ActualSizeDialog({ settings, frame, slot }: ActualSizeDialogProps): VNode {
  const messages: Messages = useMessages();
  const layout: PreviewLayout = previewLayout(messages.previewSample, frame, settings);
  const size: string = `${frame.width}×${frame.height}`;
  const hint: string = format(messages.previewActualHint, { size });
  return (
    <AlertDialog>
      <Tooltip>
        <TooltipTrigger
          render={
            <AlertDialogTrigger
              aria-label={messages.previewActualOpen}
              aria-description={hint}
              render={<Button variant="outline" className="px-0" />}
            />
          }
        >
          <MaximizeIcon aria-hidden="true" />
        </TooltipTrigger>
        <TooltipContent>{hint}</TooltipContent>
      </Tooltip>
      <AlertDialogContent className="h-[calc(100vh-2rem)] w-[calc(100vw-2rem)] grid-rows-[auto_minmax(0,1fr)_auto]">
        <AlertDialogTitle>{format(messages.previewActualTitle, { size })}</AlertDialogTitle>
        <ScrollArea aria-label={messages.previewActualScroll}>
          {/* The viewport is the base-ui part that scrolls; reached from inside, as it takes no ref here. */}
          <div
            className="mx-auto w-fit"
            ref={(picture: HTMLDivElement | null): void =>
              showCaption(layout, picture?.closest(VIEWPORT) ?? null)
            }
          >
            <CaptionPicture
              settings={settings}
              frame={frame}
              layout={layout}
              slot={slot}
              className="max-w-none"
              width={`${cssPixels(frame.width, devicePixelRatio)}px`}
            />
          </div>
        </ScrollArea>
        <div className="flex justify-end">
          <AlertDialogClose render={<Button variant="outline" />}>
            {messages.previewActualClose}
          </AlertDialogClose>
        </div>
      </AlertDialogContent>
    </AlertDialog>
  );
}
