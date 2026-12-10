import test from 'node:test';
import assert from 'node:assert/strict';
import {
  catalogLocation,
  catalogParams,
  legacySourcesRedirect,
  panelAction,
  sourceTab,
  sourceTabHref,
  sourceTabLabel,
  sourceTabName,
} from '../lib/navigation.ts';
import { catalogHref } from '../lib/catalog-state.ts';
import { bgCatalogLabel, categories, sourceTabs } from '../lib/navigation.ts';
import { statsGroups } from '../lib/stats-sections.ts';
import { pageEntries } from '../lib/palette-index.ts';

const q = (search: string) => new URLSearchParams(search);

test('a bare `/` is the overview; any catalogue parameter or `action=list` is the catalogue', () => {
  assert.equal(panelAction(q('')), 'home');
  assert.equal(panelAction(q('lang=en')), 'home');
  for (const name of catalogParams) assert.equal(panelAction(q(name + '=x')), 'list', name);
  assert.equal(panelAction(q('card_type=minion&card=BG_1')), 'list');
  assert.equal(panelAction(q('action=list')), 'list');
  assert.equal(panelAction(q('action=sources')), 'sources');
  assert.equal(panelAction(q('action=analytics&view=grid')), 'analytics');
});

test('the catalogue address never collapses to the bare `/`', () => {
  assert.equal(catalogLocation(''), '/?action=list');
  assert.equal(catalogLocation('card_type=minion'), '/?card_type=minion');
  assert.equal(catalogHref('q=murloc', { q: '' }), '/?action=list');
  assert.equal(catalogHref('view=list', { card_type: 'minion' }), '/?view=list&card_type=minion');
});

test('old source addresses move to «Источники данных» and keep their parameters', () => {
  assert.equal(
    legacySourcesRedirect(q('action=parsers&q=hs&status=fallback&section=meta')),
    '/?action=sources&q=hs&status=fallback&section=meta&tab=runs',
  );
  assert.equal(legacySourcesRedirect(q('action=parsers')), '/?action=sources&tab=runs');
  assert.equal(legacySourcesRedirect(q('action=analytics&stats=overview')), '/?action=sources');
  assert.equal(
    legacySourcesRedirect(q('action=analytics&stats=overview&rows=attention&rows_q=hsguru')),
    '/?action=sources&rows=attention&rows_q=hsguru',
  );
  // The generic table of the module `sources` (13 columns) scrolled sideways; the page is the list now.
  assert.equal(legacySourcesRedirect(q('action=analytics&stats=sources')), '/?action=sources');
  assert.equal(
    legacySourcesRedirect(q('action=analytics&stats=sources&q=hsguru&status=stale')),
    '/?action=sources&q=hsguru&status=stale',
  );
  assert.equal(
    legacySourcesRedirect(q('action=analytics&stats=providers&provider=scrape_do&days=7&source_id=3')),
    '/?action=sources&provider=scrape_do&days=7&source_id=3&tab=costs',
  );
});

test('current addresses are not redirected, and a redirect target is not redirected again', () => {
  for (const search of [
    '',
    'action=list',
    'card_type=minion&card=BG_1',
    'action=analytics',
    'action=analytics&stats=meta',
    'action=sources&tab=costs',
    'action=api_tokens',
  ])
    assert.equal(legacySourcesRedirect(q(search)), null, search);
  for (const search of [
    'action=parsers&q=x',
    'action=analytics&stats=overview',
    'action=analytics&stats=sources',
    'action=analytics&stats=providers',
  ])
    assert.equal(legacySourcesRedirect(q((legacySourcesRedirect(q(search)) ?? '').slice(2))), null, search);
});

test('the tabs of «Источники данных»: three, unknown means the list, `list` is the page itself', () => {
  assert.equal(sourceTab('costs'), 'costs');
  assert.equal(sourceTab('runs'), 'runs');
  for (const value of [null, undefined, '', 'list', 'nope']) assert.equal(sourceTab(value), 'list');
  assert.equal(sourceTabHref('list'), '/?action=sources');
  assert.equal(sourceTabHref('costs'), '/?action=sources&tab=costs');
  assert.equal(sourceTabHref('runs'), '/?action=sources&tab=runs');
  assert.deepEqual(['list', 'costs', 'runs'].map(sourceTabLabel), ['Все источники', 'Расходы', 'Запуски']);
  // The tab and the crumb after «Источники данных» do not repeat the page's name.
  assert.deepEqual(['list', 'costs', 'runs', 'x', null].map(sourceTabName), [
    'Список',
    'Расходы',
    'Запуски',
    'Список',
    'Список',
  ]);
});

test('no two menu items or crumbs share a name: statistics, catalogue, sources tabs and settings', () => {
  const names = [
    'Обзор',
    ...statsGroups.map(group => group.label),
    bgCatalogLabel,
    ...Object.values(categories),
    'Источники данных',
    ...sourceTabs.map(tab => tab.label),
    'API-токены',
    'Переводы Wiki',
  ];
  assert.deepEqual(
    names.filter((name, position) => names.indexOf(name) !== position),
    [],
  );
  // The palette offers the same tab names.
  assert.deepEqual(
    pageEntries.filter(entry => entry.key.startsWith('tab:')).map(entry => entry.label),
    ['Список источников', 'Расходы', 'Запуски'],
  );
});
