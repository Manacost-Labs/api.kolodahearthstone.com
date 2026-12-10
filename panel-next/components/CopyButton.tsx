'use client';
import { useEffect, useState } from 'react';
import { CheckIcon } from '@phosphor-icons/react/dist/ssr/Check';
import { CopyIcon } from '@phosphor-icons/react/dist/ssr/Copy';

/** Icon button; with `text` it is a labelled button («Скопировать» → «Скопировано») that announces the result. */
export function CopyButton({ value, label, text }: { value: string; label: string; text?: boolean }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <button
      type="button"
      className={text ? 'copy-button copy-button--text' : 'copy-button'}
      aria-label={copied ? `${label} скопирован` : `Скопировать ${label}`}
      title={copied ? 'Скопировано' : 'Скопировать'}
      data-copied={copied || undefined}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setCopied(true);
        } catch {}
      }}
    >
      {copied ? <CheckIcon size={14} aria-hidden="true" /> : <CopyIcon size={14} aria-hidden="true" />}
      {text && <span aria-hidden="true">{copied ? 'Скопировано' : 'Скопировать'}</span>}
      {text && (
        <span className="sr-only" role="status">
          {copied ? 'Скопировано' : ''}
        </span>
      )}
    </button>
  );
}
