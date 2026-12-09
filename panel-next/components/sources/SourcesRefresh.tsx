'use client';
import { useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { ArrowClockwiseIcon } from '@phosphor-icons/react/dist/ssr/ArrowClockwise';

/** «Обновить»: asks the server for the page again (the module answers from a short cache). */
export function SourcesRefresh() {
  const router = useRouter();
  const [pending, start] = useTransition();
  return (
    <button
      className="button secondary"
      type="button"
      disabled={pending}
      onClick={() => start(() => router.refresh())}
    >
      <ArrowClockwiseIcon size={16} aria-hidden="true" /> Обновить
    </button>
  );
}
