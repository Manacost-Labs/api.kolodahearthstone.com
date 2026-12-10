'use client';
import { useEffect, useMemo, useRef, useState } from 'react';
import { CaretDownIcon } from '@phosphor-icons/react/dist/ssr/CaretDown';
import { ColumnsIcon } from '@phosphor-icons/react/dist/ssr/Columns';
import { CaretUpIcon } from '@phosphor-icons/react/dist/ssr/CaretUp';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { ArrowsHorizontalIcon } from '@phosphor-icons/react/dist/ssr/ArrowsHorizontal';
import { columnLabel, countLabel, inferKind, rowMatches, rowNeedsAttention } from '@/lib/format';
import { columnHint } from '@/lib/column-hints';
import { fixedWidths } from '@/lib/stats-view';
import { readDirection, sortRows } from '@/lib/table-sort';
import type { Row } from '@/lib/types';
import { EmptyState, Value } from './ui';
import './DataTable.css';
import { useUrlState } from './useUrlState';
import { DropdownMenu } from './varylo-ui/navigation/DropdownMenu';
import { Tooltip } from './varylo-ui/basic/Tooltip';
import { Pagination } from './varylo-ui/navigation/Pagination';
import { SegmentedControl } from './varylo-ui/navigation/SegmentedControl';

const PAGE = 25;
// Clicks on these keep their own meaning; everything else in a row opens the details.
const INTERACTIVE = 'a,button,summary,audio,video,input,select,textarea,label,[role=button]';

export function DataTable({
  rows,
  columns,
  onDetail,
  hideCount = false,
  paged = false,
}: {
  rows: Row[];
  columns: { key: string; label: string; type?: string }[];
  onDetail?: (row: Row) => void;
  /** The page already says «1–25 из 3 082»: no second count while nothing is filtered locally. */
  hideCount?: boolean;
  /** The rows are one server page: a sort here orders only that page, and the table says so. */
  paged?: boolean;
}) {
  const [page, setPage] = useState(1);
  const [hidden, setHidden] = useState<string[]>([]);
  // Search and the attention filter are kept in the URL (rows_q, rows=attention); page.tsx strips them.
  const [query, setQuery] = useUrlState('rows_q');
  const [only, setOnly] = useUrlState('rows', 'all');
  // The sort is in the address too (rows_sort, rows_dir): a reload or a shared link shows the same order.
  const [sortParam, setSortParam] = useUrlState('rows_sort');
  const [dirParam, setDirParam] = useUrlState('rows_dir');
  const sortColumn = columns.find(col => col.key === sortParam);
  const sort = sortColumn ? { column: sortColumn, desc: readDirection(dirParam) === 'desc' } : null;
  // A table wider than its frame says so: an edge shadow while there is more to the right, and a caption.
  const scroller = useRef<HTMLDivElement>(null);
  const [reach, setReach] = useState({ wide: false, more: false });
  const rowKeys = useMemo(() => new Map(rows.map((row, index) => [row, index])), [rows]);
  const attention = useMemo(() => rows.filter(row => rowNeedsAttention(row, columns)), [rows, columns]);
  const filtered = useMemo(
    () => (only === 'attention' ? attention : rows).filter(row => rowMatches(row, columns, query)),
    [rows, attention, columns, only, query],
  );
  const ordered = useMemo(
    () => (sortColumn ? sortRows(filtered, sortColumn, readDirection(dirParam)) : filtered),
    [filtered, sortColumn, dirParam],
  );
  const totalPages = Math.max(1, Math.ceil(ordered.length / PAGE));
  const current = Math.min(page, totalPages);
  const visible = columns.filter((c, i) => i === 0 || !hidden.includes(c.key));
  // The button that opens the details is the first column with readable text (an art thumbnail cannot name a row).
  const widths = fixedWidths(visible.map(col => col.key));
  const openerKey = (visible.find(col => (col.type || inferKind(col.key)) !== 'image') ?? visible[0])?.key;
  // Numbers line up on the right edge so digits of equal weight sit in one column.
  const numeric = useMemo(() => {
    const set = new Set<string>();
    for (const col of columns) {
      const sample = rows.find(
        row => row[col.key] !== null && row[col.key] !== undefined && row[col.key] !== '',
      );
      const kind = col.type || inferKind(col.key, sample?.[col.key]);
      if (kind === 'number' || kind === 'percent') set.add(col.key);
    }
    return set;
  }, [rows, columns]);
  useEffect(() => {
    const box = scroller.current;
    if (!box) return;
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
  }, []);
  return (
    <>
      <div className="table-tools">
        {rows.length > 8 && (
          <label className="search table-search">
            <MagnifyingGlassIcon size={16} aria-hidden="true" />
            <input
              type="search"
              aria-label="Поиск по таблице"
              placeholder="Поиск по таблице"
              value={query}
              onChange={event => {
                setPage(1);
                setQuery(event.target.value);
              }}
            />
          </label>
        )}
        {(attention.length > 0 || only === 'attention') && (
          <SegmentedControl
            aria-label="Какие строки показывать"
            size="sm"
            value={only}
            onValueChange={value => {
              setPage(1);
              setOnly(value);
            }}
            options={[
              { value: 'all', label: `Все · ${rows.length}` },
              { value: 'attention', label: `Требуют внимания · ${attention.length}` },
            ]}
          />
        )}
        {!(hideCount && filtered.length === rows.length) && (
          <span className="table-count" role="status">
            {filtered.length === rows.length
              ? countLabel(rows.length, { one: 'запись', few: 'записи', many: 'записей' })
              : `${filtered.length} из ${rows.length}`}
          </span>
        )}
        {columns.length > 1 && (
          <DropdownMenu
            placement="bottom-end"
            items={[
              { type: 'label', label: 'Показывать колонки' },
              ...columns.slice(1).map(col => ({
                type: 'checkbox' as const,
                label: columnLabel(col.key, col.label),
                checked: !hidden.includes(col.key),
                onCheckedChange: (checked: boolean) =>
                  setHidden(checked ? hidden.filter(k => k !== col.key) : [...hidden, col.key]),
              })),
            ]}
            trigger={
              <button type="button" className="button secondary columns-trigger">
                <ColumnsIcon size={16} aria-hidden="true" /> Колонки
                {hidden.length > 0 && <span className="columns-count">−{hidden.length}</span>}
              </button>
            }
          />
        )}
      </div>
      {reach.wide && (
        <p className="table-scroll-hint">
          <ArrowsHorizontalIcon size={14} aria-hidden="true" /> Таблица листается вбок
        </p>
      )}
      <div className="table-frame" data-more={reach.more ? '' : undefined}>
        {/* Focusable so keyboard users can scroll a table wider than the screen. */}
        {/* biome-ignore lint/a11y/noNoninteractiveTabindex: scrollable regions must be reachable by keyboard */}
        <div ref={scroller} className="table-scroll" role="region" tabIndex={0} aria-label="Таблица данных">
          <table
            className="data-table"
            data-fixed={widths ? '' : undefined}
            style={widths ? { minWidth: widths.reduce((sum, width) => sum + width, 0) } : undefined}
          >
            {widths && (
              <colgroup>
                {visible.map((col, index) => (
                  <col key={col.key} data-key={col.key} style={{ width: widths[index] }} />
                ))}
              </colgroup>
            )}
            <thead>
              <tr>
                {visible.map(col => (
                  <th
                    key={col.key}
                    scope="col"
                    className={numeric.has(col.key) ? 'num' : undefined}
                    aria-sort={
                      sort?.column.key === col.key ? (sort.desc ? 'descending' : 'ascending') : 'none'
                    }
                  >
                    <Tooltip content={columnHint(col.key)} placement="bottom" delay={250}>
                      <button
                        type="button"
                        onClick={() => {
                          setPage(1);
                          setSortParam(col.key);
                          setDirParam(sort?.column.key === col.key && !sort.desc ? 'desc' : 'asc');
                        }}
                      >
                        {columnLabel(col.key, col.label)}
                        {sort?.column.key === col.key &&
                          (sort.desc ? (
                            <CaretDownIcon size={12} aria-hidden="true" />
                          ) : (
                            <CaretUpIcon size={12} aria-hidden="true" />
                          ))}
                      </button>
                    </Tooltip>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {ordered.slice((current - 1) * PAGE, current * PAGE).map(row => (
                // A row click is a mouse shortcut: the keyboard route is the button in the first column.
                <tr
                  key={rowKeys.get(row)}
                  className={onDetail ? 'row-clickable' : undefined}
                  onClick={
                    onDetail
                      ? event => {
                          if ((event.target as Element).closest(INTERACTIVE)) return;
                          // Focus the row's button first: the drawer hands focus back to it on close.
                          event.currentTarget.querySelector<HTMLElement>('.row-open')?.focus();
                          onDetail(row);
                        }
                      : undefined
                  }
                >
                  {visible.map(col => {
                    const cell =
                      col.type === 'text' && typeof row[col.key] === 'string' ? (
                        // Long descriptions stay readable at three lines; the full text is in the tooltip and details.
                        <span className="cell-clamp" title={String(row[col.key])}>
                          <Value value={row[col.key]} name={col.key} kind={col.type} row={row} />
                        </span>
                      ) : (
                        <Value value={row[col.key]} name={col.key} kind={col.type} row={row} />
                      );
                    return (
                      <td key={col.key} className={numeric.has(col.key) ? 'num' : undefined}>
                        {col.key === openerKey && onDetail ? (
                          <button
                            type="button"
                            className="row-open"
                            title={String(row[col.key] ?? '')}
                            aria-haspopup="dialog"
                            onClick={() => onDetail(row)}
                          >
                            {cell}
                          </button>
                        ) : (
                          cell
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {!ordered.length && (
            <EmptyState title="Ничего не найдено">Измените запрос или покажите все строки.</EmptyState>
          )}
        </div>
      </div>
      {paged && sortColumn && (
        <p className="table-sort-note" role="note">
          Порядок — внутри этой страницы
        </p>
      )}
      {totalPages > 1 && (
        <div className="table-pagination">
          <Pagination
            aria-label="Страницы таблицы"
            pageCount={totalPages}
            value={current}
            onValueChange={setPage}
            labels={{
              previous: 'Предыдущая страница',
              next: 'Следующая страница',
              page: page => `Страница ${page}`,
            }}
          />
          <span>
            Страница {current} из {totalPages}
          </span>
        </div>
      )}
    </>
  );
}
