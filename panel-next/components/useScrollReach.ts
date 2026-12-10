'use client';
import { useEffect, useRef, useState } from 'react';

/**
 * Whether a scrolling frame is wider than its box (`wide`) and has more to the right (`more`), so the table can
 * say so: an edge shadow and a caption (#239 does the same for the statistics tables). `active` says whether the
 * frame is mounted; `signal` changes when the table's width can change (columns shown, section).
 */
export function useScrollReach(active: boolean, signal: string) {
  const scroller = useRef<HTMLDivElement>(null);
  const [reach, setReach] = useState({ wide: false, more: false });
  // biome-ignore lint/correctness/useExhaustiveDependencies: `signal` re-measures when the columns change
  useEffect(() => {
    const box = scroller.current;
    if (!active || !box) return;
    const measure = () => {
      const wide = box.scrollWidth > box.clientWidth + 1;
      const more = wide && box.scrollLeft + box.clientWidth < box.scrollWidth - 1;
      setReach(prev => (prev.wide === wide && prev.more === more ? prev : { wide, more }));
    };
    measure();
    box.addEventListener('scroll', measure, { passive: true });
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    const table = box.querySelector('table');
    if (table) observer.observe(table);
    return () => {
      box.removeEventListener('scroll', measure);
      observer.disconnect();
    };
  }, [active, signal]);
  return { scroller, reach };
}
