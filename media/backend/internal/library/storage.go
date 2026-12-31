package library

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net/url"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// A target is immutable once referenced. Secrets are resolved only by
// the service, from the encrypted vault or legacy environment variables.
type Drive struct {
	Name     string
	Kind     string
	Folder   string
	ReadOnly bool
}

type Policy struct {
	Target  string
	Mode    string
	At      string
	Budget  int64
	Release bool
}

const archiveSchema = `
CREATE TABLE drives(
 name TEXT PRIMARY KEY, kind TEXT NOT NULL, folder TEXT NOT NULL, readonly INTEGER NOT NULL
);
CREATE TABLE policy(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), target TEXT NOT NULL, mode TEXT NOT NULL,
 at_time TEXT NOT NULL, budget INTEGER NOT NULL, release INTEGER NOT NULL,
 draining INTEGER NOT NULL DEFAULT 0, last_day TEXT NOT NULL DEFAULT ''
);
INSERT INTO policy VALUES(1,'','off','01:00',0,0,0,'');
CREATE TABLE archives(
 video TEXT PRIMARY KEY REFERENCES videos(id), target TEXT NOT NULL REFERENCES drives(name),
 name TEXT NOT NULL, remote_id TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
 release INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 due INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
 verified INTEGER NOT NULL DEFAULT 0, UNIQUE(target,name)
);
CREATE INDEX archive_due ON archives(state,due);
PRAGMA user_version=2;
`

var alias = regexp.MustCompile("^[A-Z][A-Z0-9_]{0,30}$")
var cid = regexp.MustCompile("^[1-9][0-9]{0,19}$")
var unsafeTitle = regexp.MustCompile(`[^\p{L}\p{N}_-]+`)
var errBudget = errors.New("smart budget insufficient; input kept, retry after archiving or increase budget")

// A large incoming item can hit the cap even below 70%. Request only enough
// eligible work to make room. The operator can retry without losing input.
func (l *Library) checkBudget(ctx context.Context, size int64) error {
	p, _, _, err := policy(ctx, l.db)
	if err != nil || p.Mode != "smart" {
		return err
	}
	if size > p.Budget {
		return errBudget
	}
	var used int64
	if err = l.db.QueryRowContext(ctx, usageSQL).Scan(&used); err != nil {
		return err
	}
	if need := used - (p.Budget - size); need > 0 {
		// Outstanding releases reduce the work to request, never the bytes
		// charged to the budget. Paused or failed jobs cannot promise space.
		_, err = l.db.ExecContext(ctx, `WITH pending AS (
   SELECT a.video,a.state,sum(v.bytes) OVER (ORDER BY a.state='waiting',a.rowid)-v.bytes AS prior
   FROM archives a JOIN videos v ON v.id=a.video
   WHERE a.release=1 AND a.state IN ('waiting','queued','verify','cleanup') AND a.error=''
   AND NOT EXISTS(SELECT 1 FROM archive_pauses p WHERE p.video=a.video))
   UPDATE archives SET state='queued' WHERE video IN (SELECT video FROM pending WHERE state='waiting' AND prior<?)
   AND (SELECT mode FROM policy)='smart'`, need)
		if err != nil {
			return err
		}
		return errBudget
	}
	return nil
}

func (d Drive) validate() error {
	if !alias.MatchString(d.Name) {
		return errors.New("use uppercase letters, digits or underscore for the drive name")
	}
	switch d.Kind {
	case "115", "115web":
		if !cid.MatchString(d.Folder) {
			return errors.New("choose a non-root 115 directory ID")
		}
	case "webdav":
		u, err := url.Parse(d.Folder)
		if err != nil || u.User != nil || u.Hostname() == "" || u.RawQuery != "" || u.Fragment != "" || u.ForceQuery || strings.ContainsAny(u.Path, "\\%\x00\r\n") || strings.Trim(u.Path, "/") == "" {
			return errors.New("choose a dedicated WebDAV directory, without credentials or query")
		}
		if u.Scheme != "https" && !(u.Scheme == "http" && (u.Hostname() == "127.0.0.1" || u.Hostname() == "::1")) {
			return errors.New("WebDAV requires HTTPS outside loopback")
		}
		for _, part := range strings.Split(strings.Trim(u.Path, "/"), "/") {
			if part == "." || part == ".." || part == "" {
				return errors.New("invalid directory")
			}
		}
		if deniedHost(u.Hostname()) {
			return errors.New("destination not allowed")
		}
	default:
		return errors.New("unsupported drive type")
	}
	return nil
}

func (l *Library) AddDrive(ctx context.Context, d Drive) error {
	if d.Kind == "115web" {
		return errors.New("bind this account through the Media website")
	}
	if err := d.validate(); err != nil {
		return err
	}
	_, err := l.db.ExecContext(ctx, "INSERT INTO drives VALUES(?,?,?,?)", d.Name, d.Kind, d.Folder, d.ReadOnly)
	if err != nil {
		return errors.New("could not add drive; use a unique name")
	}
	return nil
}
func (l *Library) RemoveDrive(ctx context.Context, name string) error {
	result, err := l.db.ExecContext(ctx, `DELETE FROM drives WHERE name=?
 AND NOT EXISTS(SELECT 1 FROM mounts WHERE target=drives.name AND state!='off')
 AND NOT EXISTS(SELECT 1 FROM archives WHERE target=drives.name)
 AND NOT EXISTS(SELECT 1 FROM policy WHERE target=drives.name)`, name)
	if err != nil {
		return err
	}
	if n, _ := result.RowsAffected(); n != 1 {
		return errors.New("unknown or referenced drive; retained")
	}
	return nil
}
func (l *Library) Drives(ctx context.Context) ([]Drive, error) {
	rows, err := l.db.QueryContext(ctx, "SELECT name,kind,folder,readonly FROM drives ORDER BY name")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var result []Drive
	for rows.Next() {
		var d Drive
		if err = rows.Scan(&d.Name, &d.Kind, &d.Folder, &d.ReadOnly); err != nil {
			return nil, err
		}
		result = append(result, d)
	}
	return result, rows.Err()
}

func (l *Library) Configure(ctx context.Context, p Policy) error {
	if p.Mode == "off" {
		p = Policy{Mode: "off", At: "01:00"}
	}
	if p.Mode != "off" && p.Mode != "instant" && p.Mode != "daily" && p.Mode != "smart" {
		return errors.New("mode must be off, instant, daily or smart")
	}
	if t, e := time.Parse("15:04", p.At); e != nil || t.Format("15:04") != p.At {
		return errors.New("expected HH:MM")
	}
	if p.Budget < 0 || p.Budget > 1<<55 || p.Mode == "smart" && (!p.Release || p.Budget == 0) {
		return errors.New("smart requires a positive budget and explicit local release")
	}
	result, err := l.db.ExecContext(ctx, `UPDATE policy SET target=?,mode=?,at_time=?,budget=?,release=?,draining=0,last_day=''
 WHERE ?='off' OR EXISTS(SELECT 1 FROM drives WHERE name=? AND readonly=0 AND (kind IN ('115','webdav')
 OR (kind='115web' AND EXISTS(SELECT 1 FROM bindings JOIN vault USING(account)
 WHERE bindings.name=drives.name AND account LIKE 'web115:%' AND retry>=0))))`, p.Target, p.Mode, p.At, p.Budget, p.Release, p.Mode, p.Target)
	if err != nil {
		return err
	}
	if n, _ := result.RowsAffected(); n != 1 {
		return errors.New("choose a writable drive")
	}
	return nil
}

type queryer interface {
	QueryRowContext(context.Context, string, ...any) *sql.Row
}

func policy(ctx context.Context, q queryer) (p Policy, drain bool, day string, err error) {
	err = q.QueryRowContext(ctx, "SELECT target,mode,at_time,budget,release,draining,last_day FROM policy").Scan(&p.Target, &p.Mode, &p.At, &p.Budget, &p.Release, &drain, &day)
	return
}

func schedule(ctx context.Context, tx *sql.Tx, v Video, p Policy, manual bool) error {
	if p.Mode == "off" {
		return nil
	}
	state := "waiting"
	if manual || p.Mode == "instant" {
		state = "queued"
	}
	ext := map[string]string{"video/mp4": ".mp4", "video/webm": ".webm", "video/x-matroska": ".mkv"}[v.MIME]
	if ext == "" || !validID.MatchString(v.ID) {
		return errors.New("invalid media")
	}
	// Keep the recognizable title while making concurrent names deterministic.
	title := strings.TrimSuffix(v.Title, filepath.Ext(v.Title))
	title = unsafeTitle.ReplaceAllString(title, "_")
	if len([]rune(title)) > 36 {
		title = string([]rune(title)[:36])
	}
	name := title + "-tg2cloud-" + v.ID + ext
	_, err := tx.ExecContext(ctx, "INSERT INTO archives(video,target,name,state,release) VALUES(?,?,?,?,?)", v.ID, p.Target, name, state, p.Release)
	return err
}

// Queue a local-only item or expedite a previously scheduled job. The
// previously recorded target and cleanup choice are never silently changed.
func (l *Library) Queue(ctx context.Context, id string) error {
	v, err := l.Get(ctx, id)
	if err != nil {
		return err
	}
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	p, _, _, err := policy(ctx, tx)
	if err != nil {
		return err
	}
	if p.Mode == "off" {
		return errors.New("enable archiving first")
	}
	var state string
	err = tx.QueryRowContext(ctx, "SELECT state FROM archives WHERE video=?", id).Scan(&state)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		var mounted bool
		if err = tx.QueryRowContext(ctx, "SELECT EXISTS(SELECT 1 FROM indexed_media WHERE video=?)", id).Scan(&mounted); err != nil {
			return err
		}
		if mounted {
			return errors.New("mounted videos cannot be archived")
		}
		err = schedule(ctx, tx, v, p, true)
	case err != nil:
		return err
	case state == "waiting" || state == "queued" || state == "verify" || state == "cleanup":
		_, err = tx.ExecContext(ctx, "UPDATE archives SET due=0,state=CASE WHEN state='waiting' THEN 'queued' ELSE state END WHERE video=?", id)
	default:
		return fmt.Errorf("already archived or busy: %s", state)
	}
	if err != nil {
		return err
	}
	return tx.Commit()
}

type Status struct {
	Policy     Policy
	LocalBytes int64
	States     map[string]int
}

func (l *Library) Status(ctx context.Context) (s Status, err error) {
	s.Policy, _, _, err = policy(ctx, l.db)
	if err != nil {
		return s, err
	}
	if err = l.db.QueryRowContext(ctx, usageSQL).Scan(&s.LocalBytes); err != nil {
		return s, err
	}
	rows, err := l.db.QueryContext(ctx, "SELECT state,count(*) FROM archives GROUP BY state")
	if err != nil {
		return s, err
	}
	defer rows.Close()
	s.States = map[string]int{}
	for rows.Next() {
		var state string
		var count int
		if err = rows.Scan(&state, &count); err != nil {
			return s, err
		}
		s.States[state] = count
	}
	return s, rows.Err()
}

const usageSQL = `SELECT coalesce(sum(bytes),0) FROM videos WHERE NOT EXISTS (SELECT 1 FROM archives WHERE video=videos.id AND state='remote')
 AND NOT EXISTS(SELECT 1 FROM indexed_media WHERE video=videos.id)`
