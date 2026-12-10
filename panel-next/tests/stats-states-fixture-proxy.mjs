// Local test helper for tests/stats-states-browser.mjs; never part of the production service.
// tests/fixture-server.mjs answers every module with `meta.stale: false` and no source. This proxy sits in front of it
// and lets the scenario raise the flags of one module's answer: `GET /proxy/flags?module=arena&stale=1&stale_cache=0&source=fixture_source_01`
// (no `module` clears them). Everything else goes through untouched.
//   PANEL_FIXTURE_PORT=19550 node tests/fixture-server.mjs &
//   STATES_PROXY_PORT=19551 STATES_PROXY_TARGET=http://127.0.0.1:19550 node tests/stats-states-fixture-proxy.mjs &
//   PANEL_BACKEND_ORIGIN=http://127.0.0.1:19551 ... npm start
import http from 'node:http';

const target = process.env.STATES_PROXY_TARGET || 'http://127.0.0.1:18768';
let flags = null;
// `GET /proxy/hang?module=sources` makes that module's analytics answers hang (10 s); no `module` clears it.
let hung = null;

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (url.pathname === '/proxy/flags') {
    const module = url.searchParams.get('module');
    flags = module
      ? {
          module,
          stale: url.searchParams.get('stale') === '1',
          stale_cache: url.searchParams.get('stale_cache') === '1',
          source: url.searchParams.get('source') || '',
        }
      : null;
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ ok: true, flags }));
  }
  if (url.pathname === '/proxy/hang') {
    hung = url.searchParams.get('module');
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ ok: true, hung }));
  }
  if (hung && url.pathname === '/analytics.php' && url.searchParams.get('module') === hung)
    await new Promise(resolve => setTimeout(resolve, 10_000));
  const upstream = await fetch(target + req.url, { headers: { cookie: req.headers.cookie || '' } });
  const body = Buffer.from(await upstream.arrayBuffer());
  const headers = Object.fromEntries(upstream.headers);
  delete headers['content-length'];
  delete headers['content-encoding'];
  let out = body;
  if (
    flags &&
    url.pathname === '/analytics.php' &&
    url.searchParams.get('module') === flags.module &&
    upstream.ok
  ) {
    const json = JSON.parse(body.toString('utf8'));
    json.meta = {
      ...json.meta,
      stale: flags.stale,
      stale_cache: flags.stale_cache,
      ...(flags.source ? { source_id: flags.source } : {}),
    };
    out = Buffer.from(JSON.stringify(json));
  }
  res.writeHead(upstream.status, headers);
  res.end(out);
});
server.listen(Number(process.env.STATES_PROXY_PORT) || 18921, '127.0.0.1');
