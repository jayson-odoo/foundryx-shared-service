'use client';

import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { MAX_ROOM_MM, MIN_ROOM_MM, validRoomSize, type Design } from '@/lib/planner3d/room';
import { cn } from '@/lib/utils';
import { RoomPlan } from './room-plan';

export const ROOM_PRESETS: { key: string; label: string; widthMm: number; lengthMm: number }[] = [
  { key: 'small', label: 'Small', widthMm: 1500, lengthMm: 2000 },
  { key: 'medium', label: 'Medium', widthMm: 2000, lengthMm: 2500 },
  { key: 'large', label: 'Large', widthMm: 2500, lengthMm: 3000 },
];

export interface RoomSizeStepProps {
  design: Design;
  onSize: (widthMm: number, lengthMm: number) => void;
  onNext: () => void;
}

function metres(mm: number): string {
  return (mm / 1000).toFixed(2);
}

/** Parse a typed size in metres; NaN when empty or not a number. */
export function parseMetres(text: string): number {
  const trimmed = text.trim().replace(',', '.');
  if (!trimmed) return Number.NaN;
  const value = Number(trimmed);
  return Number.isFinite(value) ? Math.round(value * 1000) : Number.NaN;
}

export function RoomSizeStep({ design, onSize, onNext }: RoomSizeStepProps) {
  const { widthMm, lengthMm } = design.room;
  const preset = ROOM_PRESETS.find((p) => p.widthMm === widthMm && p.lengthMm === lengthMm);
  const [typing, setTyping] = useState(!preset);
  const [width, setWidth] = useState(metres(widthMm));
  const [length, setLength] = useState(metres(lengthMm));
  const widthOk = validRoomSize(parseMetres(width));
  const lengthOk = validRoomSize(parseMetres(length));
  const range = `${MIN_ROOM_MM / 1000} to ${MAX_ROOM_MM / 1000} m`;

  const typed = (nextWidth: string, nextLength: string) => {
    const w = parseMetres(nextWidth);
    const l = parseMetres(nextLength);
    if (validRoomSize(w) && validRoomSize(l)) onSize(w, l);
  };

  return (
    <section className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 p-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="group" aria-label="Room size">
        {ROOM_PRESETS.map((p) => {
          const active = !typing && preset?.key === p.key;
          return (
            <Button
              key={p.key}
              variant="outline"
              size="lg"
              aria-pressed={active}
              className={cn('h-auto flex-col items-start gap-0.5 py-3', active && 'border-primary bg-primary/5')}
              onClick={() => {
                setTyping(false);
                setWidth(metres(p.widthMm));
                setLength(metres(p.lengthMm));
                onSize(p.widthMm, p.lengthMm);
              }}
            >
              <span className="text-sm font-semibold">{p.label}</span>
              <span className="text-xs text-muted-foreground tabular-nums">
                {metres(p.widthMm)} x {metres(p.lengthMm)} m
              </span>
            </Button>
          );
        })}
        <Button
          variant="outline"
          size="lg"
          aria-pressed={typing}
          className={cn('h-auto flex-col items-start gap-0.5 py-3', typing && 'border-primary bg-primary/5')}
          onClick={() => setTyping(true)}
        >
          <span className="text-sm font-semibold">Type it</span>
          <span className="text-xs text-muted-foreground tabular-nums">
            {metres(widthMm)} x {metres(lengthMm)} m
          </span>
        </Button>
      </div>
      {typing && (
        <div className="grid grid-cols-2 gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="planner-room-width">Width (m)</Label>
            <Input
              id="planner-room-width"
              inputMode="decimal"
              className="h-11"
              value={width}
              aria-invalid={!widthOk}
              onChange={(e) => {
                setWidth(e.target.value);
                typed(e.target.value, length);
              }}
            />
            {!widthOk && <span className="text-xs text-destructive">{range}</span>}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="planner-room-length">Length (m)</Label>
            <Input
              id="planner-room-length"
              inputMode="decimal"
              className="h-11"
              value={length}
              aria-invalid={!lengthOk}
              onChange={(e) => {
                setLength(e.target.value);
                typed(width, e.target.value);
              }}
            />
            {!lengthOk && <span className="text-xs text-destructive">{range}</span>}
          </div>
        </div>
      )}
      <div className="h-[34dvh] min-h-[180px] w-full rounded-lg border border-border p-2">
        <RoomPlan design={design} label="Room plan" />
      </div>
      <Button
        variant="primary"
        size="lg"
        className="h-12 w-full sm:ms-auto sm:w-48"
        disabled={typing && !(widthOk && lengthOk)}
        onClick={onNext}
      >
        Next
      </Button>
    </section>
  );
}
