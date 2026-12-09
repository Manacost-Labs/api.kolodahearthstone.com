'use client';
import type { CSSProperties } from 'react';
import { NamePending } from './LocaleSwitch';
import { deckTile, tileNameScale, type normalizedCard } from '@/lib/model';
import type { Row } from '@/lib/types';

export function DeckTiles({
  cards,
  cardType,
  onSelect,
  langOf,
  pendingOf,
}: {
  cards: ReturnType<typeof normalizedCard>[];
  cardType: string;
  onSelect: (row: Row) => void;
  /** The language of a translated name; without it, Cyrillic means Russian and the rest English. */
  langOf?: (card: ReturnType<typeof normalizedCard>) => string | undefined;
  /** A card whose translated name is still loading: a shimmer instead of the name. */
  pendingOf?: (card: ReturnType<typeof normalizedCard>) => boolean;
}) {
  return (
    <div className="deck-grid-viewport">
      <div className="deck-grid">
        {cards.map(card => {
          const tile = deckTile(card.row, cardType);
          const costLabel = tile.battlegrounds
            ? `уровень таверны ${tile.cost}`
            : tile.cost === '—'
              ? 'стоимость не указана'
              : `стоимость ${tile.cost}`;
          const priceLabel =
            tile.battlegrounds && tile.price
              ? `цена покупки ${tile.price} золота`
              : tile.legendary
                ? 'легендарная'
                : '';
          const pending = pendingOf?.(card) ?? false;
          return (
            <button
              type="button"
              key={card.id}
              className="deck-tile"
              lang={langOf?.(card) ?? (/[А-Яа-яЁё]/.test(card.name) ? 'ru' : 'en')}
              style={
                {
                  '--rarity': tile.color,
                  '--tile-background': tile.background,
                  '--name-scale': tileNameScale(card.name),
                } as CSSProperties
              }
              onClick={() => onSelect(card.row)}
              // Long names shrink first and are cut only below 72%; the tooltip shows them whole.
              title={pending ? undefined : card.name}
              aria-label={
                [pending ? 'название загружается' : card.name, costLabel, priceLabel]
                  .filter(Boolean)
                  .join(', ') + '. Открыть детали'
              }
            >
              {tile.image && (
                <img
                  className="deck-tile__art"
                  src={tile.image}
                  srcSet={tile.image2x ? `${tile.image} 1x, ${tile.image2x} 2x` : undefined}
                  alt=""
                  width={320}
                  height={64}
                  loading="lazy"
                  decoding="async"
                  onError={event => {
                    event.currentTarget.style.visibility = 'hidden';
                  }}
                />
              )}
              <span
                className={`deck-tile__cost${tile.battlegrounds ? ' deck-tile__cost--tavern' : ''}${tile.cost === '—' ? ' deck-tile__cost--unknown' : ''}`}
              >
                {tile.cost}
              </span>
              <span
                className="deck-tile__name"
                title={pending ? undefined : tile.battlegrounds ? `${card.name} · ${card.tribe}` : card.name}
              >
                {pending ? <NamePending /> : card.name}
              </span>
              <span
                className={`deck-tile__quantity${tile.battlegrounds ? ' deck-tile__quantity--gold' : ''}`}
                title={tile.battlegrounds && tile.price ? `Цена покупки: ${tile.price} золота` : undefined}
              >
                {tile.price}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
