'use client';

/**
 * The room from above (steps Room size and Door and window). With `onWallTap`,
 * a tap anywhere picks the nearest wall and the spot along it, so the target is
 * the whole plan, never a thin wall line.
 */
import { useRef } from 'react';
import { wallLength, type Design, type Wall } from '@/lib/planner3d/room';

export interface RoomPlanProps {
  design: Design;
  onWallTap?: (wall: Wall, alongMm: number) => void;
  /** Accessible name of the plan. */
  label: string;
}

/** Margin around the room for the size labels, as a share of the longer side. */
const PAD_SHARE = 0.12;

export function nearestWallAt(design: Design, xMm: number, zMm: number): { wall: Wall; alongMm: number } {
  const { widthMm, lengthMm } = design.room;
  const candidates: { wall: Wall; distance: number; alongMm: number }[] = [
    { wall: 'north', distance: Math.abs(zMm), alongMm: xMm },
    { wall: 'south', distance: Math.abs(lengthMm - zMm), alongMm: xMm },
    { wall: 'west', distance: Math.abs(xMm), alongMm: zMm },
    { wall: 'east', distance: Math.abs(widthMm - xMm), alongMm: zMm },
  ];
  candidates.sort((a, b) => a.distance - b.distance);
  const best = candidates[0];
  const length = wallLength(design.room, best.wall);
  return { wall: best.wall, alongMm: Math.min(Math.max(best.alongMm, 0), length) };
}

function openingLine(design: Design, wall: Wall, from: number, to: number) {
  const { widthMm: w, lengthMm: l } = design.room;
  switch (wall) {
    case 'north':
      return { x1: from, y1: 0, x2: to, y2: 0 };
    case 'south':
      return { x1: from, y1: l, x2: to, y2: l };
    case 'west':
      return { x1: 0, y1: from, x2: 0, y2: to };
    case 'east':
      return { x1: w, y1: from, x2: w, y2: to };
  }
}

export function RoomPlan({ design, onWallTap, label }: RoomPlanProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const { widthMm: w, lengthMm: l } = design.room;
  const longest = Math.max(w, l);
  const pad = longest * PAD_SHARE;
  const fontSize = pad * 0.42;

  const handleClick = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!onWallTap || !svgRef.current) return;
    const ctm = svgRef.current.getScreenCTM();
    if (!ctm) return;
    const pt = new DOMPoint(event.clientX, event.clientY).matrixTransform(ctm.inverse());
    const { wall, alongMm } = nearestWallAt(design, pt.x, pt.y);
    onWallTap(wall, alongMm);
  };

  return (
    <svg
      ref={svgRef}
      role={onWallTap ? 'button' : 'img'}
      aria-label={label}
      viewBox={`${-pad} ${-pad} ${w + pad * 2} ${l + pad * 2}`}
      className={onWallTap ? 'h-full w-full cursor-pointer select-none' : 'h-full w-full select-none'}
      onClick={handleClick}
    >
      <rect x={0} y={0} width={w} height={l} className="fill-muted stroke-foreground" strokeWidth={Math.max(w, l) / 60} />
      {design.items.map((item) => {
        const side = item.rotation === 90 || item.rotation === 270;
        const sx = side ? item.depthMm : item.alongMm;
        const sz = side ? item.alongMm : item.depthMm;
        return (
          <rect
            key={item.id}
            x={item.x - sx / 2}
            y={item.z - sz / 2}
            width={sx}
            height={sz}
            className="fill-background stroke-muted-foreground"
            strokeWidth={Math.max(w, l) / 200}
          />
        );
      })}
      {design.openings.map((opening) => {
        const line = openingLine(
          design,
          opening.wall,
          opening.centreMm - opening.widthMm / 2,
          opening.centreMm + opening.widthMm / 2,
        );
        return (
          <line
            key={opening.kind}
            data-opening={opening.kind}
            {...line}
            className={opening.kind === 'door' ? 'stroke-primary' : 'stroke-sky-500'}
            strokeWidth={Math.max(w, l) / 25}
            strokeLinecap="butt"
          />
        );
      })}
      <text
        x={w / 2}
        y={-pad * 0.35}
        textAnchor="middle"
        className="fill-muted-foreground"
        fontSize={fontSize}
      >
        {(w / 1000).toFixed(2)} m
      </text>
      <text
        x={-pad * 0.35}
        y={l / 2}
        textAnchor="middle"
        className="fill-muted-foreground"
        fontSize={fontSize}
        transform={`rotate(-90 ${-pad * 0.35} ${l / 2})`}
      >
        {(l / 1000).toFixed(2)} m
      </text>
    </svg>
  );
}
