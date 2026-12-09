'use client';
import { useEffect, useRef, useState } from 'react';
import { ImageBrokenIcon } from '@phosphor-icons/react/dist/ssr/ImageBroken';

/** Tries each URL in turn; shimmers while loading and fades the image in once it is ready. */
export function Artwork({ urls, alt = '' }: { urls: string[]; alt?: string }) {
  // A new list of links starts over: neither the link index nor «ready» may leak from the previous card.
  return <ArtworkFrame key={urls.join('\n')} urls={urls} alt={alt} />;
}

// How far outside the screen a picture counts as «should have started loading by now».
const NEAR = 200;

function ArtworkFrame({ urls, alt }: { urls: string[]; alt: string }) {
  const [index, setIndex] = useState(0);
  const [ready, setReady] = useState('');
  const image = useRef<HTMLImageElement>(null);
  const url = urls[index];
  // A cached image can finish before hydration, and onLoad / onError of that moment are lost.
  // `complete` without a size is not a failure by itself: a lazy picture far off screen reads that way
  // and has not even started. So a picture that is off screen is only watched, and once it comes near
  // the screen it is checked with a probe; a picture that is near is checked at once.
  // biome-ignore lint/correctness/useExhaustiveDependencies: index selects the image being re-checked
  useEffect(() => {
    const img = image.current;
    if (!img?.complete) return;
    const src = img.getAttribute('src') || '';
    if (img.naturalWidth) {
      setReady(src);
      return;
    }
    let stale = false;
    let probe: HTMLImageElement | undefined;
    const check = () => {
      probe = new Image();
      probe.onload = () => {
        if (!stale) setReady(src);
      };
      probe.onerror = () => {
        if (!stale) setIndex(value => value + 1);
      };
      probe.src = src;
    };
    const box = img.getBoundingClientRect();
    if (box.bottom >= -NEAR && box.top <= window.innerHeight + NEAR) check();
    const watcher = new IntersectionObserver(
      entries => {
        if (!entries.some(entry => entry.isIntersecting)) return;
        watcher.disconnect();
        if (!probe) check();
      },
      { rootMargin: `${NEAR}px` },
    );
    watcher.observe(img);
    return () => {
      stale = true;
      watcher.disconnect();
    };
  }, [index]);
  if (!url)
    return (
      <span className="artwork" data-state="missing">
        <span className="art-empty">
          <ImageBrokenIcon size={28} aria-hidden="true" />
          Нет изображения
        </span>
      </span>
    );
  return (
    <span className="artwork" data-state={ready === url ? 'ready' : 'loading'}>
      <img
        key={url}
        ref={image}
        src={url}
        alt={alt}
        loading="lazy"
        decoding="async"
        onLoad={() => setReady(url)}
        onError={() => setIndex(value => value + 1)}
      />
    </span>
  );
}
