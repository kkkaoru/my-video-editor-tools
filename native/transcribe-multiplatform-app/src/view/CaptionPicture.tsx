// Runs with bun: one frame of video as the settings would caption it, at whatever size the caller draws it.
import type { VNode } from "preact";
import type { Settings, SpeakerColor } from "../backend/types.ts";
import {
  type FrameSize,
  type PreviewLayout,
  type PreviewRow,
  previewRows,
} from "../layout/preview-layout.ts";
import { FaceSilhouette } from "./FaceSilhouette.tsx";
import { LayeredText } from "./LayeredText.tsx";
import { defaultPalette } from "./SpeakerColors.tsx";

export interface CaptionPictureProps {
  settings: Settings;
  frame: FrameSize;
  layout: PreviewLayout;
  /** The speaker row being edited. */
  slot: number | null;
  className: string;
  width: string;
}

interface SafeZoneBandProps {
  band: { x: number; width: number };
  edge: number;
  size: FrameSize;
}

/** Over the preview's bright and dark halves alike: black under white dashes holds 3:1 on both (WCAG 1.4.11). */
const SAFE_ZONE_FILL: string = "rgb(0 0 0 / 0.3)";
const SAFE_ZONE_LINE_RATIO: number = 0.005;
const SAFE_ZONE_DASH_RATIO: number = 0.02;

/** One edge's strip and the line at its inner side; a zone of no width draws nothing. */
const SafeZoneBand = ({ band, edge, size }: SafeZoneBandProps): VNode | null => {
  if (band.width <= 0) {
    return null;
  }
  const shortEdge: number = Math.min(size.width, size.height);
  const line = { x1: edge, x2: edge, y1: 0, y2: size.height, strokeWidth: shortEdge * SAFE_ZONE_LINE_RATIO };
  return (
    <g data-slot="safe-zone">
      <rect x={band.x} y={0} width={band.width} height={size.height} fill={SAFE_ZONE_FILL} />
      <line {...line} stroke="#000000" />
      <line {...line} stroke="#ffffff" strokeDasharray={String(shortEdge * SAFE_ZONE_DASH_RATIO)} />
    </g>
  );
};

export const CaptionPicture = ({
  settings,
  frame,
  layout,
  slot,
  className,
  width,
}: CaptionPictureProps): VNode => {
  // Whoever is being edited, or speaker 1 while no row is open.
  const color: SpeakerColor = settings.palette[slot ?? 0] ?? settings.palette[0] ?? defaultPalette()[0];
  return (
    /* Half bright, half dark: an outline has to hold up on both, as it must on real video. */
    <svg
      aria-hidden="true"
      className={`block bg-[linear-gradient(#a9d8ef_50%,#1f2530_50%)] ${className}`}
      viewBox={`0 0 ${frame.width} ${frame.height}`}
      style={{ width }}
    >
      {layout.face === null ? null : <FaceSilhouette face={layout.face} frame={frame} />}
      <SafeZoneBand band={{ x: 0, width: layout.safeLeftPx }} edge={layout.safeLeftPx} size={frame} />
      <SafeZoneBand
        band={{ x: frame.width - layout.safeRightPx, width: layout.safeRightPx }}
        edge={frame.width - layout.safeRightPx}
        size={frame}
      />
      {settings.speaker_count === 1 ? (
        <LayeredText
          lines={layout.lines}
          x={layout.x}
          y={layout.y}
          fontFamily={settings.font_family}
          fontPx={layout.renderedFontPx}
          lineHeightPx={layout.lineHeightPx}
          color={color}
          strokeUnitPx={layout.strokeUnitPx}
          frame={frame}
        />
      ) : (
        previewRows(layout, frame, settings).map(
          ({ line, x, y }: PreviewRow, index: number): VNode => (
            <LayeredText
              key={line}
              lines={[line]}
              x={x}
              y={y}
              fontFamily={settings.font_family}
              fontPx={layout.renderedFontPx}
              lineHeightPx={layout.lineHeightPx}
              // The first row is whoever is being edited.
              color={index === 0 ? color : (settings.palette[index] ?? color)}
              strokeUnitPx={layout.strokeUnitPx}
              frame={frame}
            />
          ),
        )
      )}
    </svg>
  );
};
