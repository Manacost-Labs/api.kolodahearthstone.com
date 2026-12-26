# Battlegrounds import snapshot

The five-minute job builds `firestone-bg-matches.facts.sqlite3` in the
directory mounted read-only at `/snapshots`. This file is disposable import
input. The live archive, its backups and the previous full snapshot
`firestone-bg-matches.snapshot.sqlite3` retain their existing paths and contents.

## Data contract

Each run attaches the live SQLite database with `mode=ro` and reads both
tables in one WAL transaction. The sequential scan of `bg_matches` can still
read overflow pages to reach `revision` after the replay payload. Only the
compact projection is written and reread. No timestamp or row count can
suppress a refresh. A missing, invalid or non-WAL source fails the job
without a full backup or an import of the previous snapshot.

The projection preserves all matches for `QueryGroups` revision calculations,
including history-only rows. It retains `catalogue` and `final_board` verbatim
so the installed Go readers apply their existing JSON semantics. Both
`ExtractPublicMatchFacts` and `QueryGroups` use only SQL NULL presence for
`post_match` and `replay_sha256`. The projection stores NULL or 1 for those
columns. An absent legacy facts table stays absent. Review these assumptions
whenever the Go queries change.

The job closes the candidate, reopens it read-only, checks the journal mode,
SQLite integrity and inserted row counts, then atomically replaces the
compact file. Preparation failures preserve the previous file. The unchanged
Go command reconciles public facts, canonical SHA-256, ordered groups and
daily totals before publication.

## Process lifetime

Use a local filesystem supporting hard links, atomic rename and advisory
`flock` across the bind mount. Keep the snapshot directory writable only by
the job owner. Before the first switch, verify any previous importer has
exited in the container. Older commands do not hold the new lock.

The host takes a nonblocking job lock and locks the previous compact inode
before replacing it. The container locks the new inode on a read-only
descriptor inherited by the importer. It checks the stable path and a unique
temporary hard link against that descriptor. A delayed command cannot use
a later generation. A detached importer keeps its lock until exit and can
reopen the stable name for reconciliation. The host cleans up only temporary
names. Never remove the stable file while an import may be running. The
installed reader treats a missing file as an empty result.

Within the existing 180-second service limit, preparation gets 120 seconds
plus 5 seconds for termination. BusyBox sends TERM to the importer at
165 seconds from job start and KILL 5 seconds later if needed. The host
bounds the Docker client at 173 seconds with a further 3 seconds to exit.
A failure or timeout requires checking the actual publication result before
assuming that an import completed.

## Local verification

From `services/hs-api` on Linux, run `bash -n scripts/sync-live-bg-matches.sh`
and `go test -count=1 -run '^TestSync' ./app/battlegrounds`. The tests use
synthetic SQLite fixtures, Bash, Python 3, util-linux and GNU coreutils.
They run the container shell locally with stand-ins for Docker and the
importer, then compare both Go readers with a full SQLite backup. A separate
environment check is needed for the real image, mount and publication stores.
