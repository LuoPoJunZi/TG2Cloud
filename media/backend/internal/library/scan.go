package library

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"errors"
	"fmt"
	"path"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

// Adapted from nianzhibai/91 backend/internal/catalog/{scan_presence,scan_results}.go
// at 2aeceecb168892596025fbfe17f2dfb5de2bddb0 (MIT, Copyright (c) 2026
// nianzhibai, ../drivelogin/LICENSE). Only a complete scan proves absence.
const mountSchema = `
CREATE TABLE IF NOT EXISTS mounts(
 target TEXT PRIMARY KEY REFERENCES drives(name),key TEXT UNIQUE NOT NULL,
 state TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 due INTEGER NOT NULL DEFAULT 0, last_ok INTEGER NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS indexed_media(
 video TEXT PRIMARY KEY REFERENCES videos(id),mount TEXT NOT NULL,
 path TEXT NOT NULL, parents TEXT NOT NULL, remote_id TEXT NOT NULL,
 category TEXT NOT NULL, etag TEXT NOT NULL, present INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS indexed_by_mount ON indexed_media(mount,present);
CREATE TRIGGER IF NOT EXISTS forget_mount AFTER DELETE ON drives BEGIN
 DELETE FROM mounts WHERE target=OLD.name;
END;
CREATE TRIGGER IF NOT EXISTS no_index_archive BEFORE INSERT ON archives
 WHEN EXISTS(SELECT 1 FROM indexed_media WHERE video=NEW.video)
 BEGIN SELECT RAISE(ABORT,'indexed media is read-only'); END;
PRAGMA user_version=10;`

const maxEntries = 50000

var errScan = errors.New("incomplete remote listing")
var errScope = errors.New("mount scope changed")
var errLimit = errors.New("scan limit reached")

type scanTarget struct {
	Drive
	key      string
	revision int64
}
type entry struct {
	name, id, etag string
	size           int64
	dir            bool
}
type scanned struct {
	entry
	folder, parents, mime, category string
}

func videoType(name string) string {
	switch strings.ToLower(path.Ext(name)) {
	case ".mp4", ".m4v":
		return "video/mp4"
	case ".mov":
		return "video/quicktime"
	case ".webm":
		return "video/webm"
	case ".mkv":
		return "video/x-matroska"
	}
	return ""
}
func segment(s string) bool {
	return s != "" && s != "." && s != ".." && len(s) <= 1024 && utf8.ValidString(s) && !strings.ContainsAny(s, "/\\") && strings.IndexFunc(s, unicode.IsControl) < 0
}
func (r remote) list(ctx context.Context, visit func(entry) error) error {
	if r.native == nil && r.web == nil {
		return r.listDAV(ctx, visit)
	}
	receive := func(e p115.Entry) error { return visit(entry{name: e.Name, id: e.ID, size: e.Size, dir: e.Directory}) }
	if r.native != nil {
		return r.native.List(ctx, receive)
	}
	web, ok := r.web.(*p115.WebArchive)
	if !ok {
		return errScan
	}
	return web.List(ctx, receive)
}

// Only descend through children returned by the configured drive. Neither
// URLs nor provider folder IDs are accepted from the browser.
func child(d Drive, e entry) Drive {
	if d.Kind == "webdav" {
		d.Folder = strings.TrimRight(d.Folder, "/") + "/" + escapeSegment(e.name)
	} else {
		d.Folder = e.id
	}
	return d
}
func (l *Library) discover(ctx context.Context, t scanTarget) ([]scanned, error) {
	var items []scanned
	seen := map[string]bool{}
	count := 0
	var walk func(Drive, string, string, int) error
	walk = func(d Drive, folder, parents string, depth int) error {
		if depth > 16 || len(folder) > 4096 || len(seen) >= 2000 {
			return errLimit
		}
		if seen[d.Folder] {
			return errScan
		}
		seen[d.Folder] = true
		if err := ctx.Err(); err != nil {
			return err
		}
		var current bool
		if err := l.db.QueryRowContext(ctx, "SELECT EXISTS(SELECT 1 FROM mounts WHERE key=? AND revision=? AND state='scanning')", t.key, t.revision).Scan(&current); err != nil {
			return err
		}
		if !current {
			return errScope
		}
		r, err := l.connect(ctx, d)
		if err != nil {
			return err
		}
		var dirs []entry
		names := map[string]bool{}
		err = r.list(ctx, func(e entry) error {
			count++
			if count > maxEntries {
				return errLimit
			}
			if !segment(e.name) || names[e.name] {
				return errScan
			}
			names[e.name] = true
			if strings.HasPrefix(e.name, ".") {
				return nil
			}
			if e.dir {
				dirs = append(dirs, e)
				return nil
			}
			mime := videoType(e.name)
			if mime == "" || e.size == 0 {
				return nil
			}
			if e.size < 0 {
				return errScan
			}
			category := t.Name
			if folder != "" {
				category = path.Base(folder)
			}
			items = append(items, scanned{e, folder, parents, mime, category})
			return nil
		})
		if err != nil {
			return err
		}
		for _, e := range dirs {
			ids := parents
			if d.Kind != "webdav" {
				ids += e.id + "/"
			}
			if err = walk(child(d, e), folder+e.name+"/", ids, depth+1); err != nil {
				return err
			}
		}
		return nil
	}
	err := walk(t.Drive, "", "", 0)
	return items, err
}

// Compare metadata only. Never load covers or rewrite unchanged rows while
// holding the library's single database connection.
func scanDelta(ctx context.Context, tx *sql.Tx, key string, pending map[string]*scanned) ([]string, error) {
	rows, err := tx.QueryContext(ctx, `SELECT i.video,v.title,v.mime,i.path,i.parents,i.remote_id,i.category
 FROM indexed_media i JOIN videos v ON v.id=i.video WHERE i.mount=? AND i.present=1`, key)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var missing []string
	for rows.Next() {
		var id string
		var old scanned
		if err = rows.Scan(&id, &old.name, &old.mime, &old.folder, &old.parents, &old.id, &old.category); err != nil {
			return nil, err
		}
		e, ok := pending[id]
		if !ok {
			missing = append(missing, id)
		} else if e.name == old.name && e.mime == old.mime && e.folder == old.folder && e.parents == old.parents && e.id == old.id && e.category == old.category {
			delete(pending, id)
		}
	}
	return missing, rows.Err()
}

func (l *Library) publishScan(ctx context.Context, t scanTarget, items []scanned, now int64) error {
	pending := make(map[string]*scanned, len(items))
	order := make([]string, 0, len(items))
	root := make(map[string]string)
	for i := range items {
		if err := ctx.Err(); err != nil {
			return err
		}
		e := &items[i]
		identity := e.id
		if t.Kind == "webdav" {
			identity = e.folder + e.name
		}
		id := fmt.Sprintf("%x", sha256.Sum256([]byte(fmt.Sprintf("mounted\x00%s\x00%s\x00%d\x00%s", t.key, identity, e.size, e.etag))))
		if _, duplicate := pending[id]; duplicate {
			return errScan
		}
		pending[id] = e
		order = append(order, id)
		if e.folder == "" {
			root[e.name] = id
		}
	}
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	result, err := tx.ExecContext(ctx, `UPDATE mounts SET state='ready',last_ok=?,due=?,error='' WHERE key=? AND revision=? AND state='scanning'`, now, now+21600, t.key, t.revision)
	if err != nil {
		return err
	}
	if n, _ := result.RowsAffected(); n != 1 {
		return errScope
	}
	// Existing managed objects must not become a second video.
	if len(root) > 0 {
		rows, err := tx.QueryContext(ctx, "SELECT name FROM archives WHERE target=?", t.Name)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var name string
			if err = rows.Scan(&name); err != nil {
				return err
			}
			delete(pending, root[name])
		}
		if err = rows.Err(); err != nil {
			return err
		}
	}
	missing, err := scanDelta(ctx, tx, t.key, pending)
	if err != nil {
		return err
	}
	for _, id := range missing {
		if _, err = tx.ExecContext(ctx, "UPDATE indexed_media SET present=0 WHERE video=?", id); err != nil {
			return err
		}
	}
	for _, id := range order {
		e := pending[id]
		if e == nil {
			continue
		}
		result, err = tx.ExecContext(ctx, `INSERT INTO videos(id,title,bytes,duration_ms,width,height,codec,mime,created_at)
   VALUES(?,?,?,0,0,0,'',?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,mime=excluded.mime
   WHERE EXISTS(SELECT 1 FROM indexed_media WHERE video=excluded.id AND mount=?)`, id, e.name, e.size, e.mime, now, t.key)
		if err != nil {
			return err
		}
		if n, _ := result.RowsAffected(); n != 1 {
			return errScope
		}
		if _, err = tx.ExecContext(ctx, `INSERT INTO indexed_media VALUES(?,?,?,?,?,?,?,1)
   ON CONFLICT(video) DO UPDATE SET path=excluded.path,parents=excluded.parents,remote_id=excluded.remote_id,category=excluded.category,present=1`,
			id, t.key, e.folder, e.parents, e.id, e.category, e.etag); err != nil {
			return err
		}
	}
	if err = pruneArtwork(ctx, tx, t.key); err != nil {
		return err
	}
	return tx.Commit()
}

func (l *Library) scanNext(ctx context.Context) (bool, error) {
	var t scanTarget
	err := l.db.QueryRowContext(ctx, `SELECT d.name,d.kind,d.folder,d.readonly,m.key,m.revision FROM mounts m JOIN drives d ON d.name=m.target
 WHERE m.state='queued' OR (m.state IN ('ready','failed') AND m.due<=?) ORDER BY due,target LIMIT 1`, time.Now().Unix()).Scan(&t.Name, &t.Kind, &t.Folder, &t.ReadOnly, &t.key, &t.revision)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	result, err := l.db.ExecContext(ctx, "UPDATE mounts SET state='scanning' WHERE key=? AND revision=? AND state IN ('queued','ready','failed')", t.key, t.revision)
	if err != nil {
		return false, err
	}
	if n, _ := result.RowsAffected(); n != 1 {
		return false, nil
	}
	scan, cancel := context.WithTimeout(ctx, 15*time.Minute)
	defer cancel()
	items, err := l.discover(scan, t)
	now := time.Now().Unix()
	if err == nil {
		err = l.publishScan(scan, t, items, now)
	}
	if err != nil && ctx.Err() == nil {
		reason := "目录读取不完整，请检查目录及连接"
		switch classifyHTTP(err) {
		case errAuth:
			reason = "授权失效，请重新连接"
		case errLimited:
			reason = "网盘限流，请稍后重试"
		case errLimit:
			reason = "扫描范围过大，请选择更小的目录"
		case context.DeadlineExceeded:
			reason = "扫描超时，请缩小范围"
		}
		_, saveErr := l.db.ExecContext(ctx, "UPDATE mounts SET state='failed',error=?,due=? WHERE key=? AND revision=? AND state='scanning'", reason, now+3600, t.key, t.revision)
		if saveErr != nil {
			return true, saveErr
		}
	}
	return true, err
}

func (l *Library) scanLoop(ctx context.Context) {
	// ServiceLock excludes another running scanner. Resume interrupted work.
	if _, err := l.db.ExecContext(ctx, "UPDATE mounts SET state='queued' WHERE state='scanning'"); err != nil {
		return
	}
	for ctx.Err() == nil {
		busy, _ := l.scanNext(ctx)
		wait := time.Minute
		if busy {
			wait = time.Second
		}
		select {
		case <-ctx.Done():
			return
		case <-l.scanWake:
		case <-time.After(wait):
		}
	}
}
