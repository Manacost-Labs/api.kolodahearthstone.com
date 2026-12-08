# Scrape.do account budget for HS Data API

The API container and scheduled Compose workers use one durable SQLite
ledger on the shared data volume. Compose configures a ceiling of 215,000
credits per UTC month and reserves its last 20,000 credits for Meta Matrix.
Every new paid HTTP call must reserve a known upper bound before starting.
A provider bill settles that reservation. A network timeout, unreadable
receipt or process crash cannot release a potentially billed reservation.

The first reservation each month reads the provider's account usage and
compares it with a conservative bound from that month's local call history
and legacy ParsesUnix charges. Timeouts, legacy content errors (which may
contain estimated prices) and other unpriced legacy calls reserve
the highest published price because the account cycle may already have reset.
Unresolved ParsesUnix submissions reserve at least the same maximum, separately
and including from earlier months. A mid-month cutover requires complete local call history for the
managed service. If earlier spend cannot be bounded, wait for a clean UTC
month with no unguarded traffic. If the opening account
usage is unavailable, the configured limiter declines paid calls. The
provider may have a different renewal date. Its /info response does not
expose that date, so the opening balance is deliberately conservative and
the local budget is not the provider's subscription quota. An unexpected
price above the reserved bound stops further paid attempts pending operator review.
Each request reserves 200 credits, the highest public standard tariff, even
when the normal price is one credit. Only the billed amount stays charged
after a valid receipt. This accommodates provider-side profile changes and may
leave up to 199 credits unused at the ceiling. An account with a custom tariff
above 200 credits per request needs a verified bound before enabling paid use.

Before activating this configuration, stop scheduling new old-revision jobs
and drain any running old-revision workers. A still-running unguarded
container is not governed by the new SQLite budget. With the shared cap
enabled, ParsesUnix remains direct-only rather than submitting an independent
SDK reservation that cannot distinguish a pre-send refusal.

HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT controls the local ceiling. The Compose
default is 215000; non-Compose clients need an explicit value to enable the
guard. HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE defaults to 20000. Priority
never overrides the hard ceiling. These settings are shared operating
configuration, not credentials. The account must not be used by unguarded
external clients if this ceiling is to be enforced across the account. The
standalone Wiki full-art script and other applications are outside this
service's limiter.

Budget denials are not successful refreshes. Do not retry using another paid
provider merely to bypass this limit. Keep the last accepted snapshot with
its real timestamp. Do not reset or delete the ledger during a month.

After the service attempts a provider refresh, query the SQLite ledger
scrape-do-budget.sqlite3 on the shared data volume in read-only mode:

    SELECT period, local_used, observed_used, pending, stopped
    FROM cycles ORDER BY period DESC LIMIT 1;

The conservative exposure is max(local_used, observed_used) plus pending
reservations and any unsettled or late-settled calls carried over from earlier months.

## Economy mode and HearthPulse

Compose enables HS_SCRAPE_DO_ECONOMY by default. Scheduled Meta Matrix
refreshes vary by window. Cached slices retain their original publication
timestamps. All advertised short-window combinations remain collectible:
All and Legend without a coin split run every 12 hours and others daily.
For economy snapshots, `GET /v1/hsguru/meta` supplies two optional numeric
fields in `meta`: `expected_refresh_hours` for the selected slice's 12-, 24-
or 72-hour schedule, and `stale_after_hours` with four hours of margin for
collection time, timer jitter and Warsaw daylight-saving changes. The
`stale` flag is based on the latter and the real `fetched_at` timestamp.
Early legacy Meta
views are derived only when the patch, rank and minimum sample match a
validated Matrix slice. Stable upstream views with unspecified parameters
are not silently replaced by different filters.

Scheduled Mulligan prioritizes archetypes and reduces coin detail. Existing
exact-deck and opponent snapshots remain readable. The primary HSGuru deck
catalog continues to refresh. The scheduled secondary job reuses cached
replay builds and stops requesting new replay pages. Firestone's existing
Legend / last-patch snapshots remain an independent recommendation source;
they are not published under HSGuru IDs.

The streamer Deck and Helix timers are installed but deliberately not
auto-enabled. Do not switch off the old timer until both Twitch application
settings are configured and a Helix update succeeds. Twitch cannot infer
the actual Hearthstone mode or deck. Keep the 5-minute HSGuru timer on
until the replacement is verified. Once switching, do not overlap the two
deck timers. The separate Deck Radar recovery job is not the live poller.
