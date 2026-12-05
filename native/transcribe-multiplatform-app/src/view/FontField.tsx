// Runs with bun: picks a font family from those installed here, searchable because a computer can
// have thousands; the look's field and each speaker's own field use the same picker.
import type { VNode } from "preact";
import { useMemo, useState } from "preact/hooks";
import {
  Combobox,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxItem,
  ComboboxList,
  ComboboxStatus,
  ComboboxTrigger,
  ComboboxValue,
} from "@/components/ui/combobox.tsx";
import { fontFamilies } from "../backend/backend.ts";
import { format, type Messages } from "../i18n/messages.ts";
import { useMessages } from "../i18n/use-messages.ts";
import { whenPresent } from "./fields.tsx";

export interface FontComboboxProps {
  label: string;
  value: string;
  onChange: (family: string) => void;
  onFailure: (error: unknown) => void;
}

export interface FontFieldProps {
  value: string;
  onChange: (family: string) => void;
  onFailure: (error: unknown) => void;
}

/** A computer can have thousands of families; only this many rows are ever in the DOM, typing finds the rest. */
const VISIBLE_ROWS: number = 100;

/** Plain substring search: the library's collation-aware default is too slow for thousands of names per key press. */
export const matchesFamily = (family: string, query: string): boolean =>
  family.toLowerCase().includes(query.toLowerCase());

/** The saved family stays listed even when this computer does not have it. */
export const familyChoices = (fonts: string[] | null, value: string): string[] => {
  const installed: string[] = fonts ?? [];
  return installed.includes(value) ? installed : [value, ...installed];
};

/** The picker alone, so a speaker's own family is chosen the same way as the look's. */
export function FontCombobox({ label, value, onChange, onFailure }: FontComboboxProps): VNode {
  const messages: Messages = useMessages();
  const [fonts, setFonts] = useState<string[] | null>(null);
  const choices: string[] = useMemo((): string[] => familyChoices(fonts, value), [fonts, value]);
  // Read on first open, because the first scan reads the header of every installed font.
  const loadFonts = (open: boolean): void => {
    if (open && fonts === null) {
      fontFamilies().then(setFonts).catch(onFailure);
    }
  };
  return (
    <>
      <Combobox
        items={choices}
        value={value}
        limit={VISIBLE_ROWS}
        filter={matchesFamily}
        onOpenChange={loadFonts}
        onValueChange={(next: string | null): void => whenPresent(next, onChange)}
      >
        <ComboboxTrigger aria-label={label}>
          <ComboboxValue />
        </ComboboxTrigger>
        <ComboboxContent aria-label={label}>
          <ComboboxInput aria-label={messages.fontSearch} />
          {fonts === null ? <ComboboxStatus>{messages.fontLoading}</ComboboxStatus> : null}
          <ComboboxEmpty>{messages.fontNoMatch}</ComboboxEmpty>
          <ComboboxList>
            {(family: string): VNode => (
              <ComboboxItem key={family} value={family}>
                {family}
              </ComboboxItem>
            )}
          </ComboboxList>
        </ComboboxContent>
      </Combobox>
      {fonts === null || fonts.includes(value) ? null : (
        <p className="text-muted-foreground">{format(messages.fontNotInstalled, { font: value })}</p>
      )}
    </>
  );
}

export function FontField({ value, onChange, onFailure }: FontFieldProps): VNode {
  const messages: Messages = useMessages();
  return (
    <div className="grid grid-cols-1 gap-2">
      <span className="text-sm font-medium">{messages.fontFamily}</span>
      <FontCombobox label={messages.fontFamily} value={value} onChange={onChange} onFailure={onFailure} />
      <p className="text-muted-foreground">{messages.fontHint}</p>
    </div>
  );
}
