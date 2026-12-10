'use client';
import { useRef, useState } from 'react';
import { ArrowsOutSimpleIcon } from '@phosphor-icons/react/dist/ssr/ArrowsOutSimple';
import { ImageIcon } from '@phosphor-icons/react/dist/ssr/Image';
import { PlayIcon } from '@phosphor-icons/react/dist/ssr/Play';
import { chosenIndex, thumbnailOf, type MediaItem } from '@/lib/card-media';
import './card-media.css';
import { Artwork } from './Artwork';
import { Modal } from './Modal';

/** The thumbnail of one version; a broken or missing picture leaves a neutral icon, never a broken-image mark. */
function Thumb({ src, video }: { src: string; video: boolean }) {
  const [broken, setBroken] = useState('');
  return (
    <span className="card-media__thumb">
      {src && broken !== src ? (
        <img src={src} alt="" loading="lazy" decoding="async" onError={() => setBroken(src)} />
      ) : (
        <ImageIcon size={22} aria-hidden="true" />
      )}
      {video && (
        <span className="card-media__play" aria-hidden="true">
          <PlayIcon size={14} weight="fill" />
        </span>
      )}
    </span>
  );
}

/** A big picture for the preview: tries the next link when one fails. */
function FullImage({ item, alt }: { item: MediaItem; alt: string }) {
  const [failed, setFailed] = useState(0);
  const url = item.urls[failed];
  if (!url) return <p className="empty">Нет изображения</p>;
  return (
    <img className="card-media__full" key={url} src={url} alt={alt} onError={() => setFailed(n => n + 1)} />
  );
}

/** Video: a still frame first, no autoplay, sound off until the reader turns it on. */
function Clip({ item, label, className }: { item: MediaItem; label: string; className?: string }) {
  return (
    <video
      className={className}
      src={item.video}
      poster={item.poster || undefined}
      aria-label={label}
      controls
      muted
      playsInline
      preload="none"
    />
  );
}

export function CardMedia({ items, title }: { items: MediaItem[]; title: string }) {
  const [choice, setChoice] = useState<string | null>(null);
  const [zoom, setZoom] = useState(false);
  const strip = useRef<HTMLDivElement>(null);
  const index = chosenIndex(items, choice);
  const item = items[index];
  const caption = item ? `${title} — ${item.label}` : title;
  const go = (to: number) => {
    const next = items[(to + items.length) % items.length];
    if (next) setChoice(next.id);
    return next;
  };

  return (
    <>
      <div className="inspector-art card-media__stage" data-golden={item?.golden || undefined}>
        {!item ? (
          <Artwork urls={[]} alt={title} />
        ) : item.type === 'video' ? (
          <Clip key={item.id} item={item} label={caption} className="card-media__video" />
        ) : (
          <Artwork key={item.id} urls={item.urls} alt={caption} />
        )}
        {item && (
          <button
            type="button"
            className="icon-button card-media__zoom"
            aria-label={`Открыть крупно: ${item.label}`}
            onClick={() => setZoom(true)}
          >
            <ArrowsOutSimpleIcon size={18} aria-hidden="true" />
          </button>
        )}
      </div>
      {items.length > 1 && (
        <div
          ref={strip}
          className="card-media__strip"
          role="radiogroup"
          aria-label="Арты карты"
          onKeyDown={event => {
            if (event.altKey || event.ctrlKey || event.metaKey) return;
            const step =
              event.key === 'ArrowRight' || event.key === 'ArrowDown'
                ? 1
                : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
                  ? -1
                  : 0;
            const target = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : null;
            if (!step && target === null) return;
            event.preventDefault();
            // Relative to the thumbnail that has the focus, which is the chosen one unless the reader clicked away.
            const at =
              event.target instanceof HTMLElement ? event.target.closest<HTMLElement>('[data-media]') : null;
            const from = items.findIndex(entry => entry.id === at?.dataset.media);
            const next = go(target ?? (from < 0 ? index : from) + step);
            strip.current?.querySelector<HTMLElement>(`[data-media="${next?.id}"]`)?.focus();
          }}
        >
          {items.map((entry, position) => (
            <button
              key={entry.id}
              type="button"
              role="radio"
              aria-checked={position === index}
              tabIndex={position === index ? 0 : -1}
              data-media={entry.id}
              className="card-media__option"
              onClick={() => setChoice(entry.id)}
            >
              <Thumb src={thumbnailOf(entry)} video={entry.type === 'video'} />
              <span className="card-media__label">{entry.label}</span>
            </button>
          ))}
        </div>
      )}
      {zoom && item && (
        // Arrows page through the arts here; the card list below stays where it is.
        // biome-ignore lint/a11y/noStaticElementInteractions: keys are only intercepted, nothing is activated
        <div
          className="card-media__zoomed"
          onKeyDown={event => {
            if (items.length < 2 || event.altKey || event.ctrlKey || event.metaKey) return;
            if (event.key === 'ArrowLeft') go(index - 1);
            else if (event.key === 'ArrowRight') go(index + 1);
          }}
        >
          <Modal title={caption} onClose={() => setZoom(false)} wide>
            <div className="card-media__big" data-golden={item.golden || undefined}>
              {item.type === 'video' ? (
                <Clip key={item.id} item={item} label={caption} className="card-media__full" />
              ) : (
                <FullImage key={item.id} item={item} alt={caption} />
              )}
            </div>
            {items.length > 1 && (
              <p className="card-media__hint">
                {item.label} · {index + 1} из {items.length} · стрелки ← → листают арты
              </p>
            )}
          </Modal>
        </div>
      )}
    </>
  );
}
