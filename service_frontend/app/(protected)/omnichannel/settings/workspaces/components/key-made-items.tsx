'use client';

import { useId } from 'react';
import { ClampedText } from '@/components/platform/clamped-text';
import { Checkbox } from '@/components/ui/checkbox';
import { Label } from '@/components/ui/label';
import type { KeyMadeItem, KeyMadeItems, RevokeKeyChoice } from '@/types/api-keys';

/** Items made with the key are switched off unless the admin keeps them. */
export const DEFAULT_REVOKE_CHOICE: RevokeKeyChoice = { switchOff: true, switchOffUnknown: false };

/** The switch-off tick shows only when something in the lists is on. */
export function offersSwitchOff(...lists: KeyMadeItem[][]): boolean {
  return lists.some((items) => items.some((item) => item.isOn));
}

type Kind = [title: string, items: KeyMadeItem[]];

/** "3 items made with this key" */
export function madeItemsLine(items: KeyMadeItems): string {
  const count =
    items.outgoingWebhooks.length + items.incomingWebhooks.length + items.automations.length;
  if (count === 0) return 'No items recorded for this key';
  return `${count} ${count === 1 ? 'item' : 'items'} made with this key`;
}

function Group({
  name,
  kinds,
  checked,
  onChange,
  labelClassName,
}: {
  name: string;
  kinds: Kind[];
  checked: boolean;
  onChange: (checked: boolean) => void;
  labelClassName?: string;
}) {
  const id = useId();
  const shown = kinds.filter(([, items]) => items.length > 0);
  if (shown.length === 0) return null;
  return (
    <div role="group" aria-label={name} className="flex min-w-0 flex-col gap-3">
      <div className="flex max-h-56 flex-col gap-3 overflow-y-auto">
        {shown.map(([title, items]) => (
          <div key={title} className="min-w-0">
            <p className="text-xs font-medium opacity-70">{title}</p>
            <ul className="mt-1 flex flex-col gap-1">
              {items.map((item) => (
                <li key={item.id} className="flex items-center justify-between gap-3 text-sm">
                  <div className="min-w-0">
                    <ClampedText text={item.name} lines={1} />
                  </div>
                  {!item.isOn && <span className="shrink-0 text-xs opacity-70">Off</span>}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      {offersSwitchOff(...shown.map(([, items]) => items)) && (
        <div className="flex items-center gap-2">
          <Checkbox id={id} checked={checked} onCheckedChange={(v) => onChange(v === true)} />
          <Label htmlFor={id} className={labelClassName}>
            Also switch them off
          </Label>
        </div>
      )}
    </div>
  );
}

/** The items by name with their switch-off ticks; shared by both dialog looks. */
export function KeyMadeItemsChoice({
  items,
  choice,
  onChange,
  labelClassName,
}: {
  items: KeyMadeItems;
  choice: RevokeKeyChoice;
  onChange: (choice: RevokeKeyChoice) => void;
  labelClassName?: string;
}) {
  const { unknownKey } = items;
  const hasUnknown = unknownKey.outgoingWebhooks.length + unknownKey.incomingWebhooks.length > 0;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Group
        name="Made with this key"
        kinds={[
          ['Outgoing webhooks', items.outgoingWebhooks],
          ['Incoming webhooks', items.incomingWebhooks],
          ['Automations', items.automations],
        ]}
        checked={choice.switchOff}
        onChange={(switchOff) => onChange({ ...choice, switchOff })}
        labelClassName={labelClassName}
      />
      {hasUnknown && (
        <div className="flex min-w-0 flex-col gap-2 border-t pt-4">
          <p className="text-sm font-semibold">Unknown key</p>
          <Group
            name="Unknown key"
            kinds={[
              ['Outgoing webhooks', unknownKey.outgoingWebhooks],
              ['Incoming webhooks', unknownKey.incomingWebhooks],
            ]}
            checked={choice.switchOffUnknown}
            onChange={(switchOffUnknown) => onChange({ ...choice, switchOffUnknown })}
            labelClassName={labelClassName}
          />
        </div>
      )}
    </div>
  );
}
