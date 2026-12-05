'use client';

/**
 * Render after Save (PLANNER-3D-PUB-S5, flow v2 frames 6a and 6b). 6a: "Change the look",
 * the input, Render and the saved 3D picture. The products get their green ticks on the Save
 * dialog's priced list (crew ruling s2). 6b: the same with one chip per phrase, Render again,
 * Before and After side by side.
 * Every state ends in a picture or a plain message with Try again.
 */
import { useState } from 'react';
import { LoaderCircleIcon } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { usePlannerRender } from '@/hooks/use-planner-render';
import { splitPhrases } from '@/lib/planner3d/capture';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import type { PlannerEditKey, PlannerRender } from '@/types/planner3d-public';

export interface RenderBlockProps {
  company: string;
  editKey: PlannerEditKey | null;
  /** The saved hero capture (an object URL). */
  picture: string;
  service?: PlannerPublicService;
}

const PROMPT_MAX = 300;

function fileUrl(render: PlannerRender, role: 'before' | 'render'): string | null {
  return render.files.find((f) => f.role === role)?.url ?? null;
}

export function RenderBlock({ company, editKey, picture, service = plannerPublicService }: RenderBlockProps) {
  const [text, setText] = useState('');
  const { state, start } = usePlannerRender(company, editKey, service);
  if (state.kind === 'unavailable') return null;

  const shown = state.kind === 'done' ? state.render : state.kind === 'idle' ? null : state.previous;
  const busy = state.kind === 'running';
  const label = state.kind === 'failed' ? 'Try again' : shown ? 'Render again' : 'Render';
  const before = shown ? fileUrl(shown, 'before') : null;
  const after = shown ? fileUrl(shown, 'render') : null;
  const chips = shown ? splitPhrases(shown.prompt) : [];

  return (
    <section aria-label="Render" className="flex flex-col gap-3">
      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy) void start(text.trim());
        }}
      >
        <Label htmlFor="planner-render-prompt">Change the look</Label>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <Input
            id="planner-render-prompt"
            value={text}
            maxLength={PROMPT_MAX}
            placeholder="e.g. warmer lighting, grey stone walls"
            className="w-full min-w-0 sm:flex-1"
            onChange={(e) => setText(e.target.value)}
          />
          <Button type="submit" variant="primary" size="lg" className="h-10 w-full shrink-0 sm:w-auto" disabled={busy}>
            {busy && <LoaderCircleIcon className="animate-spin" />}
            {label}
          </Button>
        </div>
      </form>
      {chips.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {chips.map((chip, index) => (
            <Badge key={`${index}-${chip}`} variant="secondary">
              {chip}
            </Badge>
          ))}
        </div>
      )}
      {state.kind === 'failed' && (
        <p role="alert" className="text-sm text-destructive">
          {state.message}
        </p>
      )}
      {shown && before && after ? (
        <div className="grid grid-cols-2 gap-2">
          {[
            { url: before, caption: 'Before' },
            { url: after, caption: 'After' },
          ].map((image) => (
            <figure key={image.caption} className="flex min-w-0 flex-col gap-1">
              <img src={image.url} alt={image.caption} className="aspect-[3/2] w-full rounded-md border border-border object-cover" />
              <figcaption className="text-xs text-muted-foreground">{image.caption}</figcaption>
            </figure>
          ))}
        </div>
      ) : (
        <img src={picture} alt="Your design" className="aspect-[3/2] w-full rounded-md border border-border object-cover" />
      )}
    </section>
  );
}
