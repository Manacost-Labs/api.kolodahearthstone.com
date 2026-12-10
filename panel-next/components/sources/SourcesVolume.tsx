import { formatDateTime } from '@/lib/format';
import { volumeBytes, withRest, type Volume } from '@/lib/sources-view';

const SHOWN = 6;
const share = (bytes: number, whole: number) => (whole > 0 ? Math.max(0, Math.min(1, bytes / whole)) : 0);

/** «Из чего состоит объём»: pictures by group, the catalogue database by section, API data; the parts add up to the total. */
export function SourcesVolume({ volume, headingId }: { volume: Volume; headingId: string }) {
  if (volume.parts.length === 0 && volume.missing.length === 0) return null;
  const whole = volume.parts.reduce((sum, part) => sum + part.bytes, 0);
  return (
    <section className="sources-volume" aria-labelledby={headingId}>
      <h2 id={headingId} className="sources-section-title">
        Из чего состоит объём
        <small>
          {volume.totalBytes === null
            ? 'часть данных не измерена, общий итог не показываем'
            : `всего занято ${volumeBytes(volume.totalBytes)}`}
        </small>
      </h2>
      {volume.missing.length > 0 && (
        <p role="status" className="notice">
          Нет замера: {volume.missing.join(', ')}.
        </p>
      )}
      <div className="sources-volume__parts">
        {volume.parts.map(part => (
          <article key={part.key} className="sources-volume__part" aria-label={part.label}>
            <header>
              <h3>{part.label}</h3>
              <strong>{volumeBytes(part.bytes)}</strong>
              <span>
                {(share(part.bytes, whole) * 100).toLocaleString('ru-RU', { maximumFractionDigits: 1 })} %
                объёма
              </span>
            </header>
            {part.measuredAt && (
              <p className="sources-volume__when">Замер: {formatDateTime(part.measuredAt)}</p>
            )}
            <ul>
              {withRest(part.items, SHOWN).map(item => (
                <li key={item.label}>
                  <span>{item.label}</span>
                  <span className="sources-volume__size">{volumeBytes(item.bytes)}</span>
                  <span
                    className="sources-volume__bar"
                    aria-hidden="true"
                    style={{ width: `${Math.round(share(item.bytes, part.bytes) * 100)}%` }}
                  />
                </li>
              ))}
            </ul>
          </article>
        ))}
      </div>
    </section>
  );
}
