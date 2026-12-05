// Runs with bun: caption position, size and speaker colours, with a live preview.
import type { VNode } from "preact";
import { useState } from "preact/hooks";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card.tsx";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group.tsx";
import type { Anchor, Profile, Settings, SpeakerColor } from "../backend/types.ts";
import { format, type Messages } from "../i18n/messages.ts";
import { useMessages } from "../i18n/use-messages.ts";
import { type FrameSize, type PreviewLayout, previewLayout } from "../layout/preview-layout.ts";
import { type AppStore, reportFailure } from "../state/use-app-store.ts";
import { ActualSizeDialog } from "./ActualSizeDialog.tsx";
import { CaptionPicture } from "./CaptionPicture.tsx";
import { ColorPicker } from "./ColorPicker.tsx";
import { FontField } from "./FontField.tsx";
import { AdjustField, SelectField, type SelectOption } from "./fields.tsx";
import { ProfilesCard } from "./ProfilesCard.tsx";
import { SpeakerColors } from "./SpeakerColors.tsx";

export interface StylePaneProps {
  store: AppStore;
  settings: Settings;
  profiles: Profile[];
  faceOptions: SelectOption[];
}

interface ToggleChoice<Value extends string> {
  value: Value;
  label: string;
}

interface ChoiceGroupProps<Value extends string> {
  label: string;
  value: Value;
  choices: ToggleChoice<Value>[];
  onChange: (value: Value) => void;
}

type FrameId = "landscape" | "vertical" | "uhd";

interface FrameChoice {
  id: FrameId;
  size: FrameSize;
  label: (messages: Messages) => string;
}

interface CaptionPreviewProps {
  settings: Settings;
  frame: FrameChoice;
  /** The speaker row being edited. */
  slot: number | null;
}

const PERCENT: number = 100;
const PERCENT_DECIMALS_SCALE: number = 10;
const OFFSET_LIMIT: number = 50;
const OFFSET_STEP: number = 0.5;
const SAFE_ZONE_LIMIT: number = 40;
const PREVIEW_MAX_WIDTH_PX: number = 560;
const PREVIEW_VERTICAL_WIDTH_PX: number = 200;
const LINE_HEIGHT_MIN: number = 1;
const LINE_HEIGHT_MAX: number = 3;
const LINE_HEIGHT_STEP: number = 0.001;
const ROW_SPACING_STEP: number = 0.05;
const ROWS_LEFT: string = "left";
const ROWS_CENTRED: string = "centred";
const BACKING_ON: string = "on";
const BACKING_OFF: string = "off";
const BACKING_OPACITY_SCALE: number = 100;
const SPEECH_LANGUAGES: ToggleChoice<string>[] = [
  { value: "ja", label: "日本語" },
  { value: "en", label: "English" },
  { value: "zh", label: "中文" },
  { value: "ko", label: "한국어" },
  { value: "de", label: "Deutsch" },
  { value: "fr", label: "Français" },
  { value: "es", label: "Español" },
];
const FRAMES: Record<FrameId, FrameChoice> = {
  landscape: {
    id: "landscape",
    size: { width: 1920, height: 1080 },
    label: ({ previewLandscape }: Messages): string => previewLandscape,
  },
  vertical: {
    id: "vertical",
    size: { width: 1080, height: 1920 },
    label: ({ previewVertical }: Messages): string => previewVertical,
  },
  uhd: {
    id: "uhd",
    size: { width: 3840, height: 2160 },
    label: ({ previewUhd }: Messages): string => previewUhd,
  },
};

const ChoiceGroup = <Value extends string>({
  label,
  value,
  choices,
  onChange,
}: ChoiceGroupProps<Value>): VNode => (
  <ToggleGroup
    aria-label={label}
    value={[value]}
    onValueChange={(next: string[]): void => {
      // Pressing the active choice empties `next`; one choice always stays selected.
      const chosen: ToggleChoice<Value> | undefined = choices.find(
        ({ value: choiceValue }: ToggleChoice<Value>): boolean => choiceValue === next[0],
      );
      if (chosen !== undefined) {
        onChange(chosen.value);
      }
    }}
  >
    {choices.map(
      ({ value: choiceValue, label: choiceLabel }: ToggleChoice<Value>): VNode => (
        <ToggleGroupItem key={choiceValue} value={choiceValue}>
          {choiceLabel}
        </ToggleGroupItem>
      ),
    )}
  </ToggleGroup>
);

const CaptionPreview = ({ settings, frame, slot }: CaptionPreviewProps): VNode => {
  const messages: Messages = useMessages();
  const { width, height } = frame.size;
  const layout: PreviewLayout = previewLayout(messages.previewSample, frame.size, settings);
  const widest: number = width >= height ? PREVIEW_MAX_WIDTH_PX : PREVIEW_VERTICAL_WIDTH_PX;
  return (
    <>
      {/* In a narrow window only the picture stays in view, small enough to leave room for the controls. */}
      <div
        data-slot="caption-preview"
        className="sticky top-0 z-10 bg-(--page) py-1 [--preview-most:30vh] lg:static lg:bg-transparent lg:py-0 lg:[--preview-most:70vh]"
      >
        <CaptionPicture
          settings={settings}
          frame={frame.size}
          layout={layout}
          slot={slot}
          className="mx-auto rounded-lg"
          width={`min(${widest}px, 100%, calc(var(--preview-most) * ${width} / ${height}))`}
        />
      </div>
      <p className="text-muted-foreground">
        {format(messages.previewDescription, {
          size: frame.label(messages),
          x: Math.round((layout.x / width) * PERCENT),
          y: Math.round((layout.y / height) * PERCENT),
        })}{" "}
        {format(messages.previewFontPixels, { px: layout.fontPx })}
      </p>
    </>
  );
};

export function StylePane({ store, settings, profiles, faceOptions }: StylePaneProps): VNode {
  const messages: Messages = useMessages();
  const [frameId, setFrameId] = useState<FrameId>("landscape");
  // Speaker 1 starts open, so the first look at this card shows what a row holds.
  const [openSlot, setOpenSlot] = useState<number | null>(0);
  const { placement } = settings;
  const update = (changes: Partial<Settings>): void => store.updateSettings({ ...settings, ...changes });
  const place = (changes: Partial<Settings["placement"]>): void =>
    update({ placement: { ...placement, ...changes } });
  const anchors: ToggleChoice<Anchor>[] = [
    { value: "face_above", label: messages.anchorFaceAbove },
    { value: "face_below", label: messages.anchorFaceBelow },
    { value: "video_top", label: messages.anchorVideoTop },
    { value: "video_bottom", label: messages.anchorVideoBottom },
  ];
  return (
    <div className="grid grid-cols-1 gap-6">
      <ProfilesCard store={store} settings={settings} profiles={profiles} />
      <div className="flex flex-col gap-6 lg:grid lg:grid-cols-2 lg:items-start">
        {/* First in the page so it is at the top of a narrow window; `contents` lets its picture stick to this whole column. */}
        <div className="contents lg:sticky lg:top-4 lg:col-start-2 lg:row-start-1 lg:grid lg:min-w-0 lg:grid-cols-1 lg:gap-4">
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <CardTitle>{messages.previewHeading}</CardTitle>
                <ActualSizeDialog settings={settings} frame={FRAMES[frameId].size} slot={openSlot} />
              </div>
            </CardHeader>
            <CardContent>
              <ChoiceGroup
                label={messages.previewFrameLabel}
                value={frameId}
                choices={Object.values(FRAMES).map(
                  ({ id, label }: FrameChoice): ToggleChoice<FrameId> => ({
                    value: id,
                    label: label(messages),
                  }),
                )}
                onChange={setFrameId}
              />
            </CardContent>
          </Card>
          <CaptionPreview settings={settings} frame={FRAMES[frameId]} slot={openSlot} />
        </div>
        {/* Keyboard focus scrolls clear of the sticky picture (WCAG 2.4.12). */}
        <div className="grid min-w-0 grid-cols-1 gap-6 [&_*]:scroll-mt-[calc(30vh+1rem)] lg:col-start-1 lg:row-start-1 lg:[&_*]:scroll-mt-4">
          <Card>
            <CardHeader>
              <CardTitle>{messages.positionHeading}</CardTitle>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-4">
              <ChoiceGroup
                label={messages.positionLabel}
                value={placement.anchor}
                choices={anchors}
                onChange={(anchor: Anchor): void => place({ anchor })}
              />
              <AdjustField
                label={messages.offsetX}
                value={placement.offset_x_percent}
                min={-OFFSET_LIMIT}
                max={OFFSET_LIMIT}
                step={OFFSET_STEP}
                onChange={(offset_x_percent: number): void => place({ offset_x_percent })}
              />
              <AdjustField
                label={messages.offsetY}
                value={placement.offset_y_percent}
                min={-OFFSET_LIMIT}
                max={OFFSET_LIMIT}
                step={OFFSET_STEP}
                onChange={(offset_y_percent: number): void => place({ offset_y_percent })}
              />
              <p className="text-muted-foreground">{messages.safeZoneHint}</p>
              <AdjustField
                label={messages.safeLeft}
                value={settings.safe_left_percent}
                min={0}
                max={SAFE_ZONE_LIMIT}
                step={OFFSET_STEP}
                onChange={(safe_left_percent: number): void => update({ safe_left_percent })}
              />
              <AdjustField
                label={messages.safeRight}
                value={settings.safe_right_percent}
                min={0}
                max={SAFE_ZONE_LIMIT}
                step={OFFSET_STEP}
                onChange={(safe_right_percent: number): void => update({ safe_right_percent })}
              />
              <AdjustField
                label={messages.safeTop}
                value={settings.safe_top_percent ?? 0}
                min={0}
                max={SAFE_ZONE_LIMIT}
                step={OFFSET_STEP}
                onChange={(safe_top_percent: number): void => update({ safe_top_percent })}
              />
              <AdjustField
                label={messages.safeBottom}
                value={settings.safe_bottom_percent ?? 0}
                min={0}
                max={SAFE_ZONE_LIMIT}
                step={OFFSET_STEP}
                onChange={(safe_bottom_percent: number): void => update({ safe_bottom_percent })}
              />
              <SelectField
                label={messages.faceModel}
                value={settings.face_model}
                options={faceOptions}
                onChange={(face_model: string): void => update({ face_model })}
              />
              <SelectField
                label={messages.speechLanguage}
                value={settings.language}
                options={[{ value: "auto", label: messages.languageAuto }, ...SPEECH_LANGUAGES].map(
                  (choice: ToggleChoice<string>): SelectOption => ({ ...choice, disabled: false }),
                )}
                onChange={(language: string): void => update({ language })}
              />
            </CardContent>
          </Card>
          <SpeakerColors
            palette={settings.palette}
            fontFamily={settings.font_family}
            subtitleFormat={settings.subtitle_format}
            openSlot={openSlot}
            onOpenSlotChange={setOpenSlot}
            onChange={(palette: SpeakerColor[]): void => update({ palette })}
            onFailure={(error: unknown): void => reportFailure(store.setState, error)}
          />
          <Card>
            <CardHeader>
              <CardTitle>{messages.sizeHeading}</CardTitle>
              <CardDescription>{messages.sizeHint}</CardDescription>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-4">
              <FontField
                value={settings.font_family}
                onChange={(font_family: string): void => update({ font_family })}
                onFailure={(error: unknown): void => reportFailure(store.setState, error)}
              />
              <AdjustField
                label={messages.fontSize}
                value={
                  Math.round(settings.font_ratio * PERCENT * PERCENT_DECIMALS_SCALE) / PERCENT_DECIMALS_SCALE
                }
                min={2}
                max={12}
                step={0.2}
                onChange={(percent: number): void => update({ font_ratio: percent / PERCENT })}
              />
              <AdjustField
                label={messages.captionWidth}
                value={Math.round(settings.width_ratio * PERCENT)}
                min={30}
                max={100}
                step={1}
                onChange={(percent: number): void => update({ width_ratio: percent / PERCENT })}
              />
              <AdjustField
                label={messages.captionLineHeight}
                value={settings.line_height}
                min={LINE_HEIGHT_MIN}
                max={LINE_HEIGHT_MAX}
                step={LINE_HEIGHT_STEP}
                onChange={(line_height: number): void => update({ line_height })}
              />
              <AdjustField
                label={messages.captionRowSpacing}
                value={settings.row_spacing}
                min={LINE_HEIGHT_MIN}
                max={LINE_HEIGHT_MAX}
                step={ROW_SPACING_STEP}
                onChange={(row_spacing: number): void => update({ row_spacing })}
              />
              <ChoiceGroup
                label={messages.captionRowsLeft}
                value={settings.rows_share_left ? ROWS_LEFT : ROWS_CENTRED}
                choices={[
                  { value: ROWS_LEFT, label: messages.captionRowsLeftOn },
                  { value: ROWS_CENTRED, label: messages.captionRowsLeftOff },
                ]}
                onChange={(choice: string): void => update({ rows_share_left: choice === ROWS_LEFT })}
              />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>{messages.backingHeading}</CardTitle>
              <CardDescription>{messages.backingHint}</CardDescription>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-4">
              <ChoiceGroup
                label={messages.backingHeading}
                value={settings.backing.enabled ? BACKING_ON : BACKING_OFF}
                choices={[
                  { value: BACKING_ON, label: messages.backingOn },
                  { value: BACKING_OFF, label: messages.backingOff },
                ]}
                onChange={(choice: string): void =>
                  update({ backing: { ...settings.backing, enabled: choice === BACKING_ON } })
                }
              />
              <div className="grid grid-cols-[8rem_minmax(0,1fr)] items-center gap-2">
                <span className="text-sm font-medium">{messages.backingColor}</span>
                <ColorPicker
                  label={messages.backingColor}
                  value={settings.backing.color}
                  allowTransparent={false}
                  onChange={(color: string): void => update({ backing: { ...settings.backing, color } })}
                />
              </div>
              <AdjustField
                label={messages.backingOpacity}
                value={Math.round(settings.backing.opacity * BACKING_OPACITY_SCALE)}
                min={0}
                max={BACKING_OPACITY_SCALE}
                step={1}
                onChange={(percent: number): void =>
                  update({ backing: { ...settings.backing, opacity: percent / BACKING_OPACITY_SCALE } })
                }
              />
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
