# Scrape.do account budget for HS Data API

The API container and scheduled Compose workers use one durable SQLite
ledger on the shared data volume. Compose configures a ceiling of 215,000
credits per UTC month and reserves its last 20,000 credits for Meta Matrix.
Every new paid HTTP call must reserve a known upper bound before starting.
A provider bill settles that reservation. A network timeout, unreadable
receipt or process crash cannot release a potentially billed reservation.

The first reservation each month reads the provider's account usage and
compares that with this month's local provider calls and the legacy ParsesUnix ledger. If the opening account
usage is unavailable, the configured limiter declines paid calls. The
provider may have a different renewal date. Its /info response does not
expose that date, so the opening balance is deliberately conservative and
the local budget is not the provider's subscription quota. An unexpected
price above the reserved bound stops further paid attempts pending operator review.
Known standard-domain prices are bounded by the documented profile, while
other domains reserve 200 credits. Reassess the bound before opting into
special provider-side pricing.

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
reservations and any recently started calls carried over from last month.
