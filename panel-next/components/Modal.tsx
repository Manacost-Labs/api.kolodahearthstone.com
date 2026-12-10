'use client';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { XIcon } from '@phosphor-icons/react/dist/ssr/X';
let openDialogs = 0;
let previousOverflow = '';
export function Modal({
  title,
  children,
  onClose,
  wide = false,
  bare = false,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
  /** No visible title bar; the title stays the dialog's accessible name. */
  bare?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [closing, setClosing] = useState(false);
  useEffect(() => {
    const el = dialog.current;
    el?.showModal();
    if (openDialogs++ === 0) {
      previousOverflow = document.documentElement.style.overflow;
      document.documentElement.style.overflow = 'hidden';
    }
    return () => {
      if (closeTimer.current) clearTimeout(closeTimer.current);
      el?.close();
      if (--openDialogs === 0) document.documentElement.style.overflow = previousOverflow;
    };
  }, []);
  const close = () => {
    if (closing) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      dialog.current?.close();
      return;
    }
    setClosing(true);
    closeTimer.current = setTimeout(() => dialog.current?.close(), 180);
  };
  return (
    // Backdrop clicks are a mouse shortcut; keyboard users close the dialog with Escape (onCancel).
    // biome-ignore lint/a11y/useKeyWithClickEvents: Escape is handled by the native dialog cancel event
    <dialog
      ref={dialog}
      className={wide ? 'modal modal--wide' : 'modal'}
      data-closing={closing || undefined}
      aria-label={title}
      // React bubbles the events of a dialog nested in this one (a large view of a picture) through the component
      // tree: without stopPropagation closing the inner dialog would close this one too.
      onClose={event => {
        event.stopPropagation();
        onClose();
      }}
      onCancel={event => {
        event.stopPropagation();
        event.preventDefault();
        close();
      }}
      onClick={event => {
        if (event.target !== event.currentTarget) return;
        const r = event.currentTarget.getBoundingClientRect();
        if (
          event.clientX < r.left ||
          event.clientX > r.right ||
          event.clientY < r.top ||
          event.clientY > r.bottom
        )
          close();
      }}
    >
      {!bare && (
        <header className="modal-head">
          <h2>{title}</h2>
          {/* biome-ignore lint/a11y/noAutofocus: a modal dialog must move focus inside when it opens */}
          <button type="button" className="icon-button" aria-label="Закрыть" onClick={close} autoFocus>
            <XIcon size={18} />
          </button>
        </header>
      )}
      {children}
    </dialog>
  );
}
