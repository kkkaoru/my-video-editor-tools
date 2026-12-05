// Runs with bun: one frame of video as the settings would caption it, at whatever size the caller draws it.
import type { VNode } from "preact";
import type { Backing, Settings, SpeakerColor } from "../backend/types.ts";
import {
  type FrameSize,
  measureLine,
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
/** The backend's own plate padding and line height, so the preview and the export agree. */
const BACKING_PADDING_EM: number = 0.22;
const EM_LINE_HEIGHT: number = 150.0 / 82.95580110497238;

/** The widest layer's reach in pixels: the plate covers the strokes, as `block_width` does. */
const reachPx = (color: SpeakerColor, fontPx: number): number =>
  (color.fill_width + color.outline_width + (color.rim === null ? 0 : color.rim_width)) * fontPx;

interface PlateProps {
  lines: string[];
  x: number;
  y: number;
  fontPx: number;
  lineHeightPx: number;
  backing: Backing;
  reach: number;
}

/** The zabuton behind one caption, drawn from the same numbers `backing_rect` uses. */
const Plate = ({ lines, x, y, fontPx, lineHeightPx, backing, reach }: PlateProps): VNode | null => {
  if (!backing.enabled || backing.opacity <= 0) {
    return null;
  }
  const pad: number = BACKING_PADDING_EM * fontPx;
  const widest: number = Math.max(0, ...lines.map((line) => measureLine(line, { fontPx, scale: 1 })));
  const width: number = widest + 2 * pad + 2 * reach;
  const height: number = fontPx * EM_LINE_HEIGHT + (lines.length - 1) * lineHeightPx + 2 * pad + 2 * reach;
  return (
    <rect
      data-slot="backing"
      x={x - width / 2}
      y={y - height / 2}
      width={width}
      height={height}
      fill={backing.color}
      fillOpacity={backing.opacity}
    />
  );
};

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
        <>
          <Plate
            lines={layout.lines}
            x={layout.x}
            y={layout.y}
            fontPx={layout.renderedFontPx}
            lineHeightPx={layout.lineHeightPx}
            backing={color.backing ?? settings.backing}
            reach={reachPx(color, layout.renderedFontPx)}
          />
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
        </>
      ) : (
        previewRows(layout, frame, settings).map(({ line, x, y }: PreviewRow, index: number): VNode => {
          const rowColor: SpeakerColor = index === 0 ? color : (settings.palette[index] ?? color);
          return (
            <g key={line}>
              <Plate
                lines={[line]}
                x={x}
                y={y}
                fontPx={layout.renderedFontPx}
                lineHeightPx={layout.lineHeightPx}
                backing={rowColor.backing ?? settings.backing}
                reach={reachPx(rowColor, layout.renderedFontPx)}
              />
              <LayeredText
                lines={[line]}
                x={x}
                y={y}
                fontFamily={settings.font_family}
                fontPx={layout.renderedFontPx}
                lineHeightPx={layout.lineHeightPx}
                color={rowColor}
                strokeUnitPx={layout.strokeUnitPx}
                frame={frame}
              />
            </g>
          );
        })
      )}
    </svg>
  );
};
