package library

import (
	"context"
	"crypto/sha1"
	"database/sql"
	"errors"
	"fmt"
	"hash"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
)

type Job struct {
	Drive                        `json:"Drive"`
	Video, Name, RemoteID, State string
	Size, Verified, Due          int64
	Release                      bool
	Attempts                     int
	Error                        string
}

func (l *Library) job(ctx context.Context, id string) (j Job, err error) {
	err = l.db.QueryRowContext(ctx, `SELECT d.name,d.kind,d.folder,d.readonly,a.video,a.name,a.remote_id,a.state,v.bytes,a.verified,a.due,a.release,a.attempts,a.error
 FROM archives a JOIN drives d ON d.name=a.target JOIN videos v ON v.id=a.video WHERE a.video=?`, id).
		Scan(&j.Drive.Name, &j.Kind, &j.Folder, &j.ReadOnly, &j.Video, &j.Name, &j.RemoteID, &j.State, &j.Size, &j.Verified, &j.Due, &j.Release, &j.Attempts, &j.Error)
	return
}

func (l *Library) Jobs(ctx context.Context) ([]Job, error) {
	rows, err := l.db.QueryContext(ctx, `SELECT video FROM archives ORDER BY error<>'' DESC,state NOT IN ('remote','kept') DESC,rowid DESC LIMIT 100`)
	if err != nil {
		return nil, err
	}
	var ids []string
	for rows.Next() {
		var id string
		if err = rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		ids = append(ids, id)
	}
	rows.Close()
	if err = rows.Err(); err != nil {
		return nil, err
	}
	var jobs []Job
	for _, id := range ids {
		j, e := l.job(ctx, id)
		if e != nil {
			return nil, e
		}
		jobs = append(jobs, j)
	}
	return jobs, nil
}

// Service uses a separate SQLite write lock. The OS releases it on crash.
// Import/configuration commands can still use the main database independently.
func (l *Library) ServiceLock() (func(), error) {
	name := filepath.Join(filepath.Dir(l.files), "service.lock.db")
	if err := checkSQLite(name); err != nil {
		return nil, err
	}
	path := filepath.ToSlash(name)
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	uri := url.URL{Scheme: "file", Path: path, RawQuery: "_txlock=immediate"}
	db, err := sql.Open("sqlite", uri.String())
	if err != nil {
		return nil, err
	}
	tx, err := db.Begin()
	if err != nil {
		db.Close()
		return nil, errors.New("Media service already running or lock unavailable")
	}
	return func() { tx.Rollback(); db.Close() }, nil
}

func (l *Library) next(ctx context.Context, now time.Time) (string, error) {
	return l.nextAlongside(ctx, now, "")
}

func (l *Library) nextAlongside(ctx context.Context, now time.Time, other string) (string, error) {
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return "", err
	}
	defer tx.Rollback()
	p, draining, day, err := policy(ctx, tx)
	if err != nil || p.Mode == "off" {
		return "", err
	}
	today := now.Format("2006-01-02")
	if (p.Mode == "daily" || p.Mode == "smart") && day != today && now.Format("15:04") >= p.At {
		if _, err = tx.Exec("UPDATE archives SET state='queued' WHERE state='waiting'"); err != nil {
			return "", err
		}
		day = today
	}
	if p.Mode == "instant" {
		if _, err = tx.Exec("UPDATE archives SET state='queued' WHERE state='waiting'"); err != nil {
			return "", err
		}
	}
	if p.Mode == "smart" {
		var used int64
		if err = tx.QueryRow(usageSQL).Scan(&used); err != nil {
			return "", err
		}
		if used >= p.Budget*70/100 {
			draining = true
		}
		if used <= p.Budget*30/100 {
			draining = false
		}
	}
	if _, err = tx.Exec("UPDATE policy SET draining=?,last_day=? WHERE draining<>? OR last_day<>?", draining, day, draining, day); err != nil {
		return "", err
	}
	var id string
	// A second job may overlap readback, but never start another write
	// to the same target/account while the first receipt is outstanding.
	err = tx.QueryRow(`WITH busy AS (
 SELECT a.video,a.target,a.remote_id,b.account FROM archives a LEFT JOIN bindings b ON b.name=a.target WHERE a.video=?
 ), cooling AS (
 SELECT target FROM archives WHERE error IN ('authorization','limited') AND due>?
 ) SELECT video FROM archives WHERE
  (state IN ('queued','verify','cleanup') OR (? AND state='waiting')) AND due<=?
  AND video NOT IN (SELECT video FROM busy)
  AND video NOT IN (SELECT video FROM archive_pauses)
  AND NOT EXISTS (SELECT 1 FROM busy WHERE busy.remote_id='' AND
    (busy.target=archives.target OR busy.account=(SELECT account FROM bindings WHERE name=archives.target)))
  AND target NOT IN (SELECT target FROM cooling)
  AND target NOT IN (SELECT name FROM bindings WHERE account IN
    (SELECT account FROM bindings JOIN cooling ON bindings.name=cooling.target))
  ORDER BY state='cleanup' DESC, due, rowid LIMIT 1`, other, now.Unix(), draining && other == "", now.Unix()).Scan(&id)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return "", err
	}
	return id, tx.Commit()
}

func (l *Library) fail(ctx context.Context, j Job, now time.Time, cause error) error {
	cause = classifyHTTP(cause)
	reason := "transfer"
	switch {
	case errors.Is(cause, errLimited):
		reason = "limited"
	case errors.Is(cause, errAuth):
		reason = "authorization"
	case errors.Is(cause, errConflict):
		reason = "verification"
	case errors.Is(cause, errAbsent):
		reason = "missing"
	case errors.Is(cause, errLocal):
		reason = "local"
	}
	wait := min(3600, 60<<min(j.Attempts, 6))
	if reason == "limited" {
		wait = max(wait, 300)
	}
	if reason == "authorization" || reason == "verification" {
		wait = 3600
	}
	_, err := l.db.ExecContext(ctx, "UPDATE archives SET attempts=attempts+1,due=?,error=? WHERE video=?", now.Unix()+int64(wait), reason, j.Video)
	if err != nil {
		return err
	}
	return errors.New("archive delayed: " + reason)
}

var errLocal = errors.New("local file changed")

// Tick handles at most one job. Verify before writing to reconcile a lost
// response, and verify again on any later attempt to clean up.
func (l *Library) Tick(ctx context.Context, now time.Time) (bool, error) {
	l.worker.Lock()
	slot := 0
	if l.active[0] != "" {
		slot = 1
	}
	if l.active[slot] != "" {
		l.worker.Unlock()
		return false, nil
	}
	id, err := l.nextAlongside(ctx, now, l.active[1-slot])
	if err != nil || id == "" {
		l.worker.Unlock()
		return false, err
	}
	l.active[slot] = id
	l.meters[slot] = new(meter.Tracker)
	ctx = meter.Track(ctx, l.meters[slot])
	l.worker.Unlock()
	defer func() { l.worker.Lock(); l.active[slot] = ""; l.meters[slot] = nil; l.worker.Unlock() }()
	j, err := l.job(ctx, id)
	if err != nil {
		return false, err
	}
	if !validID.MatchString(id) || j.ReadOnly || j.Size <= 0 {
		return false, errors.New("invalid archive job")
	}
	r, err := l.connect(ctx, j.Drive)
	if err != nil {
		return true, l.fail(ctx, j, now, err)
	}
	return l.processArchive(ctx, now, j, r)
}

func (l *Library) processArchive(ctx context.Context, now time.Time, j Job, r remote) (bool, error) {
	id := j.Video
	started := time.Now()
	current := func() time.Time { return now.Add(time.Since(started).Truncate(time.Second)) }
	fail := func(e error) (bool, error) { return true, l.fail(ctx, j, current(), e) }
	path := filepath.Join(l.files, id)
	if j.State == "cleanup" {
		g := l.gate(id)
		if !g.TryLock() {
			_, e := l.db.ExecContext(ctx, "UPDATE archives SET due=? WHERE video=?", now.Unix()+60, id)
			return true, e
		}
		g.Unlock()
	}
	remoteID, err := r.verify(ctx, j)
	if errors.Is(err, errAbsent) && j.RemoteID == "" && j.Verified == 0 {
		// Wait for a second absence after a lost response before resubmitting.
		if j.Kind == "115web" && j.State == "verify" && j.Error != "missing" {
			return fail(errAbsent)
		}
		meter.Begin(ctx, "local")
		f, info, e := regular(path)
		// Compute the 115 protocol digest during the mandatory SHA-256 pass.
		var protocol hash.Hash
		if r.web != nil || r.native != nil {
			protocol = sha1.New()
		}
		if e != nil || verifyOpen(ctx, f, info, id, j.Size, protocol) != nil {
			if f != nil {
				f.Close()
			}
			return fail(errLocal)
		}
		// Publish intent before issuing the write. Never overwrite a remote object.
		_, e = l.db.ExecContext(ctx, "UPDATE archives SET state='verify',error='' WHERE video=?", id)
		if e != nil {
			f.Close()
			return false, e
		}
		var sum string
		if protocol != nil {
			sum = fmt.Sprintf("%X", protocol.Sum(nil))
		}
		meter.Begin(ctx, "upload")
		remoteID, e = r.put(l.uploadContext(ctx, j, r.account), j, f, sum)
		f.Close()
		if e != nil {
			return fail(e)
		}
		if _, e = l.db.ExecContext(ctx, "UPDATE archives SET remote_id=? WHERE video=?", remoteID, id); e != nil {
			return false, e
		}
		j.RemoteID = remoteID
		meter.Begin(ctx, "confirm")
		select {
		case l.wake <- struct{}{}:
		default:
		}
		remoteID, err = r.verify(ctx, j)
	}
	if err != nil {
		return fail(err)
	}
	state := "kept"
	if j.Release {
		state = "cleanup"
	}
	// One durable change switches playback and records the cleanup obligation.
	_, err = l.db.ExecContext(ctx, `UPDATE archives SET state=?,remote_id=?,verified=?,attempts=0,due=0,error='' WHERE video=?`, state, remoteID, current().Unix(), id)
	if err != nil {
		return false, err
	}
	if !j.Release {
		return true, nil
	}
	meter.Begin(ctx, "cleanup")
	gate := l.gate(id)
	if !gate.TryLock() {
		_, err = l.db.ExecContext(ctx, "UPDATE archives SET due=? WHERE video=?", current().Unix()+60, id)
		return true, err
	}
	defer gate.Unlock()
	if ctx.Err() != nil {
		return true, ctx.Err()
	}
	if err = l.removeVerified(ctx, path, id, j.Size); err != nil {
		return fail(errLocal)
	}
	_, err = l.db.ExecContext(ctx, "UPDATE archives SET state='remote' WHERE video=?", id)
	return true, err
}

func (l *Library) removeVerified(ctx context.Context, path, id string, size int64) error {
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil || !info.Mode().IsRegular() || info.Size() != size {
		return errLocal
	}
	if verifyLocal(ctx, path, id, size) != nil {
		return errLocal
	}
	p, _, _, e := policy(ctx, l.db)
	if e != nil || p.Mode == "off" || ctx.Err() != nil {
		return errLocal
	}
	last, err := os.Lstat(path)
	if err != nil || !os.SameFile(info, last) || !info.ModTime().Equal(last.ModTime()) || last.Size() != size {
		return errLocal
	}
	return os.Remove(path)
}

func (l *Library) gate(id string) *sync.RWMutex {
	return &l.playing[(int(id[0])*31+int(id[1]))%len(l.playing)]
}

func (l *Library) Run(ctx context.Context) {
	var group sync.WaitGroup
	group.Go(func() { l.renewLoop(ctx) })
	group.Go(func() { l.scanLoop(ctx) })
	group.Go(func() { l.artLoop(ctx) })
	for range l.active {
		group.Go(func() { l.archiveLoop(ctx) })
	}
	group.Wait()
}

func (l *Library) archiveLoop(ctx context.Context) {
	for ctx.Err() == nil {
		bounded, cancel := context.WithTimeout(ctx, 6*time.Hour)
		busy, err := l.Tick(bounded, time.Now())
		cancel()
		if err != nil && ctx.Err() == nil {
			fmt.Fprintln(os.Stderr, "Media archive delayed; check jobs")
		}
		wait := 30 * time.Second
		if busy && err == nil {
			wait = time.Second
		}
		select {
		case <-ctx.Done():
			return
		case <-l.wake:
		case <-time.After(wait):
		}
	}
}
