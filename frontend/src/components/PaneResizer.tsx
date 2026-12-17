import { useRef, type PointerEvent } from "react";
import { paneBounds, useLayoutStore, type PaneWidth } from "../store/layoutStore";

export default function PaneResizer({ pane, label, panelId, width, max }: {
  pane: PaneWidth;
  label: string;
  panelId: string;
  width: number;
  max: number;
}) {
  const setWidth = useLayoutStore((s) => s.setWidth);
  const { min, initial } = paneBounds[pane];
  const drag = useRef<{ pointerId: number; x: number; width: number } | null>(null);

  function start(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || !event.isPrimary) return;
    drag.current = { pointerId: event.pointerId, x: event.clientX, width };
    event.currentTarget.focus();
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function adjust(value: number) {
    setWidth(pane, Math.min(value, max));
  }

  return (
    <div
      className="pane-resizer"
      role="separator"
      aria-label={label}
      aria-orientation="vertical"
      aria-controls={panelId}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={width}
      aria-valuetext={`${width} pixels`}
      tabIndex={0}
      onPointerDown={start}
      onPointerMove={(event) => {
        if (drag.current?.pointerId === event.pointerId) {
          adjust(drag.current.width + event.clientX - drag.current.x);
        }
      }}
      onLostPointerCapture={() => { drag.current = null; }}
      onDoubleClick={() => adjust(initial)}
      onKeyDown={(event) => {
        const step = event.shiftKey ? 40 : 16;
        const values: Record<string, number> = {
          ArrowLeft: width - step, ArrowRight: width + step, Home: min, End: max,
        };
        if (!Object.prototype.hasOwnProperty.call(values, event.key)) return;
        event.preventDefault();
        adjust(values[event.key]);
      }}
    />
  );
}
