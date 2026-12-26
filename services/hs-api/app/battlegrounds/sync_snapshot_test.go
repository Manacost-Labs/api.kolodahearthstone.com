//go:build linux

package battlegrounds

import (
	"bytes"
	"context"
	"database/sql"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"
	"time"
)

const compactName = "firestone-bg-matches.facts.sqlite3"
const fullName = "firestone-bg-matches.snapshot.sqlite3"

// Replace only Docker transport and the importer. Execute the container shell
// locally, with host equivalents of the BusyBox applets and no inherited host locks.
func snapshotCommand(t *testing.T, dir, source string, env ...string) *exec.Cmd {
	t.Helper()
	const docker = `#!/bin/bash
set -eu
[[ "$1" == exec && "$2" == test ]]
shift 2
exec 8>&- 9>&-
: > "$TEST_DIR/client"
if [[ ${STALL:-} == docker ]]; then exec sleep 4; fi
mount=$SNAP_DIR
if [[ ${UNMOUNTED:-} ]]; then mount="$TEST_DIR/unmounted"; fi
set -- "${@//\/snapshots\//$mount\/}"
set -- "${@//\/bin\/busybox /}"
set -- "${@//\/app\/hs-api/$TEST_DIR\/hs-api}"
if [[ ${DELAY_CLIENT:-} ]]; then
    printf '%s\0' "$@" > "$TEST_DIR/delayed"
    exit 35
fi
if [[ ${BREAK_CLIENT:-} ]]; then
    export CLIENT_PID=$$
    "$@"
    exit 1
fi
export IN_CONTAINER=1
exec "$@"
`
	const importer = `#!/bin/bash
set -eu
[[ $# == 6 && "$1 $2 $3" == "bg-matches sync --sqlite" && "$5" == --source-position ]]
[[ "$6" =~ ^live-[0-9]{8}T[0-9]{6}Z$ ]]
: > "$TEST_DIR/started"
ln -fT -- "$4" "$TEST_DIR/input"
if [[ ${CLIENT_PID:-} ]]; then
    exec 6<"$4"
    kill -TERM "$CLIENT_PID"
    read -r -t 10 <&3
    [[ "$4" -ef /proc/self/fd/6 ]]
    echo done >&4
fi
if [[ ${STALL:-} == importer ]]; then
    trap '' TERM
    exec sleep 4
fi
exit "${IMPORT_STATUS:-0}"
`
	for name, script := range map[string]string{"docker": docker, "hs-api": importer} {
		// A detached import may still be executing the existing stand-in.
		path := filepath.Join(dir, name)
		if _, err := os.Stat(path); err == nil {
			continue
		}
		if err := os.WriteFile(path, []byte(script), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	ctx, cancel := context.WithTimeout(t.Context(), 15*time.Second)
	t.Cleanup(cancel)
	cmd := exec.CommandContext(ctx, "bash", "../../scripts/sync-live-bg-matches.sh")
	cmd.Env = append([]string{
		"PATH=" + dir + ":/usr/bin:/bin", "CONTAINER=test", "SOURCE_DB=" + source,
		"SNAP_DIR=" + filepath.Join(dir, "snapshots"), "LOCK_FILE=" + filepath.Join(dir, "lock"),
		"TEST_DIR=" + dir,
	}, env...)
	return cmd
}

func walFixture(t *testing.T, dir, stage string) (string, *sql.DB) {
	t.Helper()
	source := createPilotSQLiteFixture(t, dir, stage)
	db, err := sql.Open("sqlite", source)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	db.SetMaxOpenConns(1)
	execFixture(t, db, "PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0")
	return source, db
}

func execFixture(t *testing.T, db *sql.DB, stmt string) {
	t.Helper()
	if _, err := db.Exec(stmt); err != nil {
		t.Fatal(err)
	}
}

func fileInfo(t *testing.T, path string) os.FileInfo {
	t.Helper()
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	return info
}

func checkFiles(t *testing.T, dir string, want ...string) {
	t.Helper()
	entries, err := os.ReadDir(filepath.Join(dir, "snapshots"))
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, entry := range entries {
		names = append(names, entry.Name())
	}
	if !reflect.DeepEqual(names, want) {
		t.Errorf("snapshot directory contains %v, want %v", names, want)
	}
}

func compareConsumers(t *testing.T, original, projected string) {
	t.Helper()
	full, compact := NewSQLiteStore(original), NewSQLiteStore(projected)
	want, err := full.ExtractPublicMatchFacts(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	got, err := compact.ExtractPublicMatchFacts(t.Context())
	if err != nil || !reflect.DeepEqual(got, want) || CanonicalFactsSHA256(got) != CanonicalFactsSHA256(want) {
		t.Fatalf("public facts or canonical hash differ, err=%v", err)
	}
	day, patch, beast, zero := "2026-12-05", "37.2", "BEAST", "ZERO_KEY"
	for i, filter := range []GroupsFilter{
		{}, {Day: &day}, {Patch: &patch}, {Tribe: &beast}, {Tribe: &zero},
		{Day: &day, Patch: &patch, Tribe: &beast},
	} {
		before, err := full.QueryGroups(t.Context(), filter)
		if err != nil {
			t.Fatal(err)
		}
		after, err := compact.QueryGroups(t.Context(), filter)
		if err != nil || !reflect.DeepEqual(after, before) ||
			!reflect.DeepEqual(aggregateByDay(after.Groups), aggregateByDay(before.Groups)) {
			t.Fatalf("groups, revision or day totals differ for filter %d, err=%v", i, err)
		}
	}
}

func TestSyncSnapshot(t *testing.T) {
	// Compare against the old job's actual SQLite backup, including committed
	// WAL frames and excluding an ongoing writer's uncommitted transaction.
	const backup = `
import sqlite3, sys
from pathlib import Path
src = sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.execute("PRAGMA journal_mode=DELETE")
dst.close()
src.close()
`
	for _, stage := range []string{"base", "late_zip", "revoked", "edge_cases", "legacy_no_facts", "empty"} {
		t.Run(stage, func(t *testing.T) {
			dir := t.TempDir()
			source, writer := walFixture(t, dir, stage)
			execFixture(t, writer, `UPDATE bg_matches SET revision=17, post_match=hex(zeroblob(524288)),
				replay_sha256='', replay_zip=zeroblob(1048576) WHERE rowid=1;
				UPDATE bg_matches SET post_match=NULL WHERE rowid=2;
				BEGIN IMMEDIATE; UPDATE bg_matches SET revision=99`)
			if err := os.Mkdir(filepath.Join(dir, "snapshots"), 0o755); err != nil {
				t.Fatal(err)
			}
			full := filepath.Join(dir, "snapshots", fullName)
			if out, err := exec.CommandContext(t.Context(), "python3", "-c", backup, source, full).CombinedOutput(); err != nil {
				t.Fatalf("reference backup: %v\n%s", err, out)
			}
			previous := fileInfo(t, full)
			if out, err := snapshotCommand(t, dir, source).CombinedOutput(); err != nil {
				t.Fatalf("sync failed: %v\n%s", err, out)
			}
			execFixture(t, writer, "ROLLBACK")
			input := filepath.Join(dir, "input")
			info := fileInfo(t, input)
			t.Logf("full=%d bytes, import=%d bytes", previous.Size(), info.Size())
			if info.Size() > 128*1024 || info.Mode().Perm() != 0o444 {
				t.Errorf("unexpected import size or permissions: %d bytes, %v", info.Size(), info.Mode())
			}
			if !os.SameFile(previous, fileInfo(t, full)) {
				t.Fatal("original full snapshot was replaced")
			}
			if !os.SameFile(info, fileInfo(t, filepath.Join(dir, "snapshots", compactName))) {
				t.Fatal("import did not use the stable compact file")
			}
			checkFiles(t, dir, compactName, fullName)
			compareConsumers(t, full, input)
			compareConsumers(t, source, input)
		})
	}
}

func assertAbsent(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		t.Fatalf("unexpected file %s, err=%v", filepath.Base(path), err)
	}
}

func TestSyncPreparationFailures(t *testing.T) {
	// Reuse read-only inputs. Only the schema and journal cases need a writer.
	base, _ := walFixture(t, t.TempDir(), "base")
	prior := createPilotSQLiteFixture(t, t.TempDir(), "revoked")
	for _, fault := range []string{
		"missing", "corrupt", "rollback", "schema", "null_id", "source_alias", "symlink",
		"source_lock", "destination_lock", "missing_lock", "-wal", "-shm", "-journal",
	} {
		t.Run(fault, func(t *testing.T) {
			dir := t.TempDir()
			source, old := base, prior
			var db *sql.DB
			if fault == "rollback" || fault == "schema" || fault == "null_id" {
				source, db = walFixture(t, dir, "base")
			}
			snaps := filepath.Join(dir, "snapshots")
			if err := os.Mkdir(snaps, 0o755); err != nil {
				t.Fatal(err)
			}
			final := filepath.Join(snaps, compactName)
			link := os.Link
			wantFiles := []string{compactName}
			var env []string
			switch fault {
			case "source_lock":
				env = append(env, "LOCK_FILE="+source)
			case "destination_lock":
				env = append(env, "LOCK_FILE="+final)
			case "missing_lock":
				source = filepath.Join(dir, "missing")
				env = append(env, "LOCK_FILE="+source)
			case "missing":
				source = filepath.Join(dir, "missing")
			case "corrupt":
				source = filepath.Join(dir, "corrupt")
				if err := os.WriteFile(source, []byte("invalid"), 0o600); err != nil {
					t.Fatal(err)
				}
			case "rollback":
				execFixture(t, db, "PRAGMA journal_mode=DELETE")
			case "schema":
				execFixture(t, db, "ALTER TABLE bg_match_facts DROP COLUMN final_board")
			case "null_id":
				execFixture(t, db, "UPDATE bg_matches SET review_id=NULL WHERE rowid=1")
			case "source_alias":
				old = source
			case "symlink":
				link = os.Symlink
			default:
				if err := os.WriteFile(final+fault, []byte("sidecar"), 0o600); err != nil {
					t.Fatal(err)
				}
				wantFiles = append(wantFiles, compactName+fault)
			}
			if err := link(old, final); err != nil {
				t.Fatal(err)
			}
			previous := fileInfo(t, final)
			if out, err := snapshotCommand(t, dir, source, env...).CombinedOutput(); err == nil {
				t.Errorf("unsafe source or destination accepted: %s", out)
			}
			if !os.SameFile(previous, fileInfo(t, final)) {
				t.Fatal("previous snapshot replaced")
			}
			checkFiles(t, dir, wantFiles...)
			assertAbsent(t, filepath.Join(dir, "client"))
			if fault == "missing" || fault == "missing_lock" {
				assertAbsent(t, source)
			}
		})
	}
}

func TestSyncImportFailure(t *testing.T) {
	for _, scenario := range []string{"exit", "unmounted"} {
		t.Run(scenario, func(t *testing.T) {
			dir := t.TempDir()
			source, _ := walFixture(t, dir, "base")
			env := "IMPORT_STATUS=36"
			if scenario == "unmounted" {
				env = "UNMOUNTED=1"
			}
			cmd := snapshotCommand(t, dir, source, env)
			if out, err := cmd.CombinedOutput(); err == nil {
				t.Fatalf("unexpected success: %s", out)
			}
			fileInfo(t, filepath.Join(dir, "client"))
			if scenario == "unmounted" {
				assertAbsent(t, filepath.Join(dir, "started"))
			} else if cmd.ProcessState.ExitCode() != 36 {
				t.Fatal("import failure status lost")
			}
			checkFiles(t, dir, compactName)
			compareConsumers(t, source, filepath.Join(dir, "snapshots", compactName))
		})
	}
}

func TestSyncHostLock(t *testing.T) {
	dir := t.TempDir()
	source, _ := walFixture(t, dir, "base")
	cmd := snapshotCommand(t, dir, source)
	// Hold the same lock in a separate process for the entire invocation.
	locked := exec.CommandContext(t.Context(), "flock", filepath.Join(dir, "lock"), "timeout", "3", "bash", cmd.Args[1])
	locked.Env = cmd.Env
	if out, err := locked.CombinedOutput(); err != nil {
		t.Fatalf("contended job did not skip promptly: %v\n%s", err, out)
	}
	assertAbsent(t, filepath.Join(dir, "client"))
	assertAbsent(t, filepath.Join(dir, "snapshots", compactName))
}

// A disconnected client must not allow the next run to replace a file
// still needed by the first importer's second read and reconciliation.
func TestSyncDetachedImporter(t *testing.T) {
	dir := t.TempDir()
	source, writer := walFixture(t, dir, "base")
	wait, resume, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer resume.Close()
	ack, done, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer ack.Close()
	cmd := snapshotCommand(t, dir, source, "BREAK_CLIENT=1")
	cmd.ExtraFiles = []*os.File{wait, done}
	err = cmd.Run()
	wait.Close()
	done.Close()
	if err == nil {
		t.Fatal("client disconnect reported success")
	}
	first := fileInfo(t, filepath.Join(dir, "input"))
	execFixture(t, writer, "UPDATE bg_matches SET revision=23")
	if out, err := snapshotCommand(t, dir, source).CombinedOutput(); err != nil {
		t.Fatalf("concurrent job did not skip: %v\n%s", err, out)
	}
	if !os.SameFile(first, fileInfo(t, filepath.Join(dir, "input"))) {
		t.Error("concurrent importer started after client disconnect")
	}
	if _, err := resume.WriteString("continue\n"); err != nil {
		t.Fatal(err)
	}
	if err := ack.SetReadDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if data, err := io.ReadAll(ack); err != nil || string(data) != "done\n" {
		t.Fatalf("detached importer lost its original file: %v", err)
	}
	if !os.SameFile(first, fileInfo(t, filepath.Join(dir, "snapshots", compactName))) {
		t.Fatal("snapshot replaced during reconciliation")
	}
	if out, err := snapshotCommand(t, dir, source).CombinedOutput(); err != nil {
		t.Fatalf("sync after detached import: %v\n%s", err, out)
	}
	compareConsumers(t, source, filepath.Join(dir, "input"))
}

func TestSyncDelayedStart(t *testing.T) {
	dir := t.TempDir()
	source, _ := walFixture(t, dir, "base")
	cmd := snapshotCommand(t, dir, source, "DELAY_CLIENT=1")
	if err := cmd.Run(); err == nil || cmd.ProcessState.ExitCode() != 35 {
		t.Fatal("expected disconnected client before startup")
	}
	raw, err := os.ReadFile(filepath.Join(dir, "delayed"))
	if err != nil {
		t.Fatal(err)
	}
	if out, err := snapshotCommand(t, dir, source).CombinedOutput(); err != nil {
		t.Fatalf("subsequent run: %v\n%s", err, out)
	}
	if err := os.Remove(filepath.Join(dir, "started")); err != nil {
		t.Fatal(err)
	}
	args := bytes.Split(bytes.TrimSuffix(raw, []byte{0}), []byte{0})
	late := exec.CommandContext(t.Context(), string(args[0]))
	for _, arg := range args[1:] {
		late.Args = append(late.Args, string(arg))
	}
	late.Env = cmd.Env
	if err := late.Run(); err == nil || late.ProcessState == nil {
		t.Error("delayed command accepted a newer snapshot")
	}
	assertAbsent(t, filepath.Join(dir, "started"))
}

func TestSyncTimeouts(t *testing.T) {
	// Shorten one deadline at a time. Only the importer ignores TERM.
	const timer = `#!/bin/bash
set -eu
stage=$4
if [[ ${IN_CONTAINER:-} ]]; then stage=importer; fi
if [[ "$stage" == "$STALL" ]]; then
    [[ $1 == -k && $2 -gt 0 && $3 -gt 0 && $(( $2 + $3 )) -lt 180 ]]
    shift 3
    exec /usr/bin/timeout -k 0.2 0.5 "$@"
fi
exec /usr/bin/timeout "$@"
`
	for _, stage := range []string{"python3", "docker", "importer"} {
		t.Run(stage, func(t *testing.T) {
			dir := t.TempDir()
			source, _ := walFixture(t, dir, "base")
			if err := os.WriteFile(filepath.Join(dir, "timeout"), []byte(timer), 0o700); err != nil {
				t.Fatal(err)
			}
			if stage == "python3" {
				if err := os.WriteFile(filepath.Join(dir, "sitecustomize.py"), []byte("import time; time.sleep(4)"), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			status := 124
			if stage == "importer" {
				status = 137
			}
			cmd := snapshotCommand(t, dir, source, "STALL="+stage, "PYTHONPATH="+dir)
			if err := cmd.Run(); err == nil || cmd.ProcessState.ExitCode() != status {
				t.Fatalf("stuck %s: exit code %d, want %d", stage, cmd.ProcessState.ExitCode(), status)
			}
			if stage == "python3" {
				checkFiles(t, dir)
				assertAbsent(t, filepath.Join(dir, "client"))
			} else {
				checkFiles(t, dir, compactName)
			}
			if stage == "importer" {
				fileInfo(t, filepath.Join(dir, "started"))
			}
		})
	}
}

func TestSyncSingleWALView(t *testing.T) {
	// Commit from a second connection exactly as SQLite prepares to read
	// the facts. This run must see neither update and the next must see both.
	const interleave = `
import os, sqlite3
from pathlib import Path
connect = sqlite3.connect
marker = Path(os.environ["TEST_DIR"]) / "committed"
def authorize(action, table, column, database, trigger):
    if action == sqlite3.SQLITE_READ and table == "bg_match_facts" and not marker.exists():
        writer = connect(os.environ["SOURCE_DB"], timeout=0)
        with writer:
            writer.execute("UPDATE bg_matches SET revision=23")
            writer.execute("UPDATE bg_match_facts SET patch='37.4'")
        writer.close()
        marker.touch()
    return sqlite3.SQLITE_OK

def observed(*args, **kwargs):
    db = connect(*args, **kwargs)
    db.set_authorizer(authorize)
    return db
sqlite3.connect = observed
`
	dir := t.TempDir()
	source, _ := walFixture(t, dir, "base")
	before := createPilotSQLiteFixture(t, t.TempDir(), "base")
	if err := os.WriteFile(filepath.Join(dir, "sitecustomize.py"), []byte(interleave), 0o600); err != nil {
		t.Fatal(err)
	}
	if out, err := snapshotCommand(t, dir, source, "PYTHONPATH="+dir).CombinedOutput(); err != nil {
		t.Fatalf("sync failed: %v\n%s", err, out)
	}
	fileInfo(t, filepath.Join(dir, "committed"))
	input := filepath.Join(dir, "input")
	compareConsumers(t, before, input)
	if out, err := snapshotCommand(t, dir, source).CombinedOutput(); err != nil {
		t.Fatalf("refresh failed: %v\n%s", err, out)
	}
	compareConsumers(t, source, input)
}
