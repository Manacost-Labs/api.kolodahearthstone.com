// Local test helper for tests/sources-browser.mjs; never part of the production service.
// tests/fixture-server.mjs answers the module `sources` with the keys every module has (summary, columns, rows, meta).
// This proxy sits in front of it and adds what only `sources` has — `warnings`, `outside_registry`, `usage_totals`, `volume` —
// from tests/fixtures/analytics-data.mjs, so the page can be checked without changing the shared fixture server.
//   PANEL_FIXTURE_PORT=18920 node tests/fixture-server.mjs &
//   SOURCES_PROXY_PORT=18921 SOURCES_PROXY_TARGET=http://127.0.0.1:18920 node tests/sources-fixture-proxy.mjs &
//   PANEL_BACKEND_ORIGIN=http://127.0.0.1:18921 ... npm start
import http from 'node:http';
import { moduleAnswer } from './fixtures/analytics-data.mjs';

const target = process.env.SOURCES_PROXY_TARGET || 'http://127.0.0.1:18768';
const extras = ['warnings', 'outside_registry', 'usage_totals', 'volume'];

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  const upstream = await fetch(target + req.url, { headers: { cookie: req.headers.cookie || '' } });
  const body = Buffer.from(await upstream.arrayBuffer());
  const headers = Object.fromEntries(upstream.headers);
  delete headers['content-length'];
  delete headers['content-encoding'];
  let out = body;
  if (url.pathname === '/analytics.php' && url.searchParams.get('module') === 'sources' && upstream.ok) {
    const answer = moduleAnswer('sources', { params: {} }, url.searchParams);
    const json = JSON.parse(body.toString('utf8'));
    for (const key of extras) json[key] = answer[key];
    out = Buffer.from(JSON.stringify(json));
  }
  res.writeHead(upstream.status, headers);
  res.end(out);
});
server.listen(Number(process.env.SOURCES_PROXY_PORT) || 18921, '127.0.0.1');
