package library

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"
)

type mountInfo struct {
	Art                               bool
	Generated, Deferred               int
	Name, Kind, State, Error, Binding string
	Count, Revision                   int
	Last, Next                        string
}
type mountPage struct {
	Usage string
	Items []mountInfo
	Busy  bool
}

func (l *Library) visibleMounts(ctx context.Context) ([]string, error) {
	rows, err := l.db.QueryContext(ctx, `SELECT target FROM mounts m WHERE state!='off'
 AND EXISTS(SELECT 1 FROM indexed_media WHERE mount=m.key AND present=1) ORDER BY target`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var names []string
	for rows.Next() {
		var name string
		if err := rows.Scan(&name); err != nil {
			return nil, err
		}
		names = append(names, name)
	}
	return names, rows.Err()
}

func mountBinding(d Drive) string {
	return fmt.Sprintf("%x", sha256.Sum256([]byte(d.Name+"\x00"+d.Kind+"\x00"+d.Folder)))
}

func (l *Library) mountPage(w http.ResponseWriter, r *http.Request) {
	var p mountPage
	c, err := l.controls(r.Context())
	if err != nil {
		unavailable(w)
		return
	}
	p.Usage = fmt.Sprintf("今日读取 %.1f / %d MiB · 缓存 %.1f / %.1f MiB", float64(c.Used)/mib, c.Daily, float64(c.Stored)/mib, float64(c.Limit)/mib)
	if c.Reason != "" {
		p.Usage += " · " + c.Reason
	}
	rows, err := l.db.QueryContext(r.Context(), `SELECT d.name,d.kind,d.folder,coalesce(m.state,'off'),coalesce(m.revision,0),
 coalesce(m.last_ok,0),coalesce(m.due,0),coalesce(m.error,''),
 EXISTS(SELECT 1 FROM art_enabled WHERE mount=m.key),
 (SELECT count(*) FROM indexed_media i JOIN art_jobs a ON a.video=i.video WHERE i.mount=m.key AND a.due=0),
 (SELECT count(*) FROM indexed_media i JOIN art_jobs a ON a.video=i.video WHERE i.mount=m.key AND a.due>1),
 (SELECT count(*) FROM indexed_media i WHERE i.mount=m.key AND i.present=1)
 FROM drives d LEFT JOIN mounts m ON m.target=d.name ORDER BY d.name`)
	if err != nil {
		unavailable(w)
		return
	}
	defer rows.Close()
	for rows.Next() {
		var item mountInfo
		var folder string
		var last, next int64
		if rows.Scan(&item.Name, &item.Kind, &folder, &item.State, &item.Revision, &last, &next, &item.Error, &item.Art, &item.Generated, &item.Deferred, &item.Count) != nil {
			unavailable(w)
			return
		}
		item.Binding = mountBinding(Drive{Name: item.Name, Kind: item.Kind, Folder: folder})
		if last > 0 {
			item.Last = time.Unix(last, 0).Format("01-02 15:04")
		}
		if next > 0 {
			item.Next = time.Unix(next, 0).Format("01-02 15:04")
		}
		if item.State == "scanning" || item.State == "queued" {
			p.Busy = true
		}
		p.Items = append(p.Items, item)
	}
	if rows.Err() != nil {
		unavailable(w)
		return
	}
	if p.Busy {
		w.Header().Set("Refresh", "5; url=/mounts")
	}
	l.render(w, r, listing{Admin: true, Mounts: &p})
}

func (l *Library) changeMount(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	f := r.PostForm
	op := f.Get("action")
	name := f.Get("name")
	rev, err := strconv.Atoi(f.Get("revision"))
	if err != nil || rev < 0 || !alias.MatchString(name) {
		http.Error(w, "无效目录", 400)
		return
	}
	ctx := r.Context()
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		unavailable(w)
		return
	}
	defer tx.Rollback()
	var d Drive
	if tx.QueryRowContext(ctx, "SELECT name,kind,folder,readonly FROM drives WHERE name=?", name).Scan(&d.Name, &d.Kind, &d.Folder, &d.ReadOnly) != nil || mountBinding(d) != f.Get("binding") {
		http.Error(w, "目录已变化，请刷新", 409)
		return
	}
	var res sql.Result
	switch {
	case op == "mount" && f.Get("confirm") == "yes" && rev == 0:
		res, err = tx.ExecContext(ctx, "INSERT INTO mounts(target,key,state) VALUES(?,?,'queued') ON CONFLICT DO NOTHING", name, rand.Text())
	case op == "mount" && f.Get("confirm") == "yes":
		res, err = tx.ExecContext(ctx, "UPDATE mounts SET state='queued',revision=revision+1,due=0 WHERE target=? AND revision=? AND state='off'", name, rev)
	case op == "refresh":
		res, err = tx.ExecContext(ctx, "UPDATE mounts SET state='queued',revision=revision+1,due=0 WHERE target=? AND revision=? AND state IN ('ready','failed')", name, rev)
	case op == "enable-art" || op == "clear-art":
		res, err = tx.ExecContext(ctx, "UPDATE mounts SET revision=revision+1 WHERE target=? AND revision=? AND state IN ('ready','failed')", name, rev)
	case op == "off":
		res, err = tx.ExecContext(ctx, "UPDATE mounts SET state='off',revision=revision+1,due=0,error='' WHERE target=? AND revision=? AND state!='off'", name, rev)
		if err == nil {
			_, err = tx.ExecContext(ctx, "UPDATE indexed_media SET present=0 WHERE mount=(SELECT key FROM mounts WHERE target=?)", name)
		}
	default:
		http.Error(w, "请确认挂载范围", 400)
		return
	}
	if err != nil {
		unavailable(w)
		return
	}
	if n, _ := res.RowsAffected(); n != 1 {
		http.Error(w, "状态已变化，请刷新", 409)
		return
	}
	if op == "off" || op == "clear-art" || op == "enable-art" || op == "mount" && f.Get("art") == "yes" {
		var key string
		if tx.QueryRowContext(ctx, "SELECT key FROM mounts WHERE target=?", name).Scan(&key) != nil {
			unavailable(w)
			return
		}
		if op == "off" || op == "clear-art" {
			_, err = tx.ExecContext(ctx, "DELETE FROM art_enabled WHERE mount=?", key)
			if err == nil {
				err = pruneArtwork(ctx, tx, key)
			}
		} else {
			_, err = tx.ExecContext(ctx, "INSERT OR IGNORE INTO art_enabled VALUES(?,?)", key, rand.Text())
		}
		if err != nil {
			unavailable(w)
			return
		}
	}
	if tx.Commit() != nil {
		unavailable(w)
		return
	}
	select {
	case l.scanWake <- struct{}{}:
	default:
	}
	http.Redirect(w, r, "/mounts", 303)
}

func (l *Library) mountedJob(ctx context.Context, v Video) (Job, string, error) {
	var j Job
	var folder, chain, etag string
	err := l.db.QueryRowContext(ctx, `SELECT d.name,d.kind,d.folder,i.path,i.parents,i.remote_id,i.etag
 FROM indexed_media i JOIN mounts m ON m.key=i.mount JOIN drives d ON d.name=m.target
 WHERE i.video=? AND i.present=1 AND m.state!='off'`, v.ID).Scan(&j.Drive.Name, &j.Kind, &j.Folder, &folder, &chain, &j.RemoteID, &etag)
	if err != nil {
		return j, "", err
	}
	j.ReadOnly = true
	j.Size, j.Video, j.Name = v.Size, v.ID, v.Title
	if !segment(j.Name) {
		return j, "", errScope
	}
	ids := strings.Split(chain, "/")
	if folder != "" {
		for k, name := range strings.Split(strings.TrimSuffix(folder, "/"), "/") {
			if !segment(name) || k >= 16 {
				return j, "", errScope
			}
			if j.Kind == "webdav" {
				j.Drive = child(j.Drive, entry{name: name})
				continue
			}
			if k >= len(ids) || !cid.MatchString(ids[k]) {
				return j, "", errScope
			}
			// Recheck each 115 parent so a directory moved outside the mount
			// cannot remain accessible under a previously indexed file ID.
			r, e := l.connect(ctx, j.Drive)
			if e != nil {
				return j, "", e
			}
			found := false
			e = r.list(ctx, func(item entry) error {
				if item.dir && item.id == ids[k] && item.name == name {
					found = true
				}
				return nil
			})
			if e != nil || !found {
				return j, "", errScope
			}
			j.Folder = ids[k]
		}
	}
	return j, etag, nil
}

func (l *Library) playIndex(w http.ResponseWriter, req *http.Request, v Video) bool {
	j, etag, err := l.mountedJob(req.Context(), v)
	if errors.Is(err, sql.ErrNoRows) {
		return false
	}
	if err == nil && l.streamRemote(w, req, v, j, etag) {
		return true
	}
	unavailable(w)
	return true
}
