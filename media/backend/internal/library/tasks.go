package library

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"
)

// Adapted from nianzhibai/91 backend/internal/catalog/remote_upload_jobs.go
// (2aeceecb168892596025fbfe17f2dfb5de2bddb0), bounded job listing and guarded
// transitions. Copyright (c) 2026 nianzhibai. MIT: ../drivelogin/LICENSE.
const taskLimit = 20

type taskRow struct {
	ID, Title, Target, State, Error, Stage, Token string
	Size, Bytes, Due                              int64
	BytesPerSecond, IdleSeconds, Resumed          int64
	Attempts                                      int
	Release, Paused                               bool
	HasCover                                      bool
}
type taskPage struct {
	Items        []taskRow
	Page         int
	More         bool
	Mode, Target string
	Release      bool
}

func (l *Library) taskPage(w http.ResponseWriter, r *http.Request) {
	l.render(w, r, listing{Admin: true, Tasks: true})
}

const taskSource = ` FROM catalog c
 LEFT JOIN archives a ON a.video=c.id
 LEFT JOIN archive_pauses h ON h.video=c.id `

// Include the captured policy for unscheduled videos: a stale page cannot
// redirect a batch or unexpectedly enable deletion of verified local copies.
func (t taskRow) token() string {
	return fmt.Sprintf("%s:%s:%s:%t:%t:%d:%d:%s", t.ID, t.State, t.Target, t.Release, t.Paused, t.Attempts, t.Due, t.Error)
}
func (l *Library) tasks(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	filter, search := q.Get("filter"), strings.TrimSpace(q.Get("q"))
	page := 1
	if q.Get("page") != "" {
		page, _ = strconv.Atoi(q.Get("page"))
	}
	where := map[string]string{
		"":        "a.video IS NOT NULL",
		"active":  "c.id IN (?1,?2)",
		"waiting": "a.state IN ('waiting','queued','verify','cleanup') AND a.error='' AND h.video IS NULL AND c.id NOT IN (?1,?2)",
		"failed":  "a.error<>'' AND c.id NOT IN (?1,?2)",
		"paused":  "h.video IS NOT NULL",
		"done":    "a.state IN ('kept','remote')",
		"local":   "c.state='local' AND a.video IS NULL",
	}[filter]
	if where == "" || page < 1 || page > 1000000 || len(search) > 512 {
		http.Error(w, "筛选无效", 400)
		return
	}
	ctx := r.Context()
	p, _, _, err := policy(ctx, l.db)
	if err != nil {
		unavailable(w)
		return
	}
	out := taskPage{Items: []taskRow{}, Page: page, Mode: p.Mode, Target: p.Target, Release: p.Release}
	l.worker.Lock()
	active, trackers := l.active, l.meters
	l.worker.Unlock()
	rows, err := l.db.QueryContext(ctx, `SELECT c.id,c.title,c.bytes,c.state,coalesce(a.target,?4),coalesce(a.release,?5),
 coalesce(a.error,''),coalesce(a.attempts,0),coalesce(a.due,0),h.video IS NOT NULL,c.has_cover`+taskSource+
		" WHERE "+where+` AND (?3='' OR instr(lower(c.title),lower(?3))>0 OR instr(lower(a.target),lower(?3))>0)
 ORDER BY c.id IN (?1,?2) DESC, a.error<>'' DESC, h.video IS NOT NULL, c.state IN ('kept','remote'), c.created_at DESC,c.id
 LIMIT ?6 OFFSET ?7`, active[0], active[1], search, p.Target, p.Release, taskLimit+1, (page-1)*taskLimit)
	if err != nil {
		unavailable(w)
		return
	}
	defer rows.Close()
	for rows.Next() {
		var t taskRow
		if err = rows.Scan(&t.ID, &t.Title, &t.Size, &t.State, &t.Target, &t.Release, &t.Error, &t.Attempts, &t.Due, &t.Paused, &t.HasCover); err != nil {
			unavailable(w)
			return
		}
		if len(out.Items) == taskLimit {
			out.More = true
			break
		}
		for i, id := range active {
			if id == t.ID && trackers[i] != nil {
				t.Stage, t.Bytes, t.BytesPerSecond, t.IdleSeconds, t.Resumed = trackers[i].Progress(time.Now())
				t.Bytes = min(t.Size, max(int64(0), t.Bytes))
			}
		}
		t.Token = t.token()
		out.Items = append(out.Items, t)
	}
	if rows.Err() != nil {
		unavailable(w)
		return
	}
	writeJSON(w, out)
}

func (l *Library) changeTasks(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	action := r.PostForm.Get("action")
	tokens := strings.Split(r.PostForm.Get("items"), ",")
	switch action {
	case "queue", "retry", "pause", "resume":
	default:
		http.Error(w, "无效操作", 400)
		return
	}
	seen := map[string]bool{}
	for _, token := range tokens {
		id, _, ok := strings.Cut(token, ":")
		if len(tokens) > taskLimit || !ok || !validID.MatchString(id) || seen[id] {
			http.Error(w, "请选择本页的有效任务", 400)
			return
		}
		seen[id] = true
	}
	changed, err := l.applyTasks(r.Context(), action, tokens)
	if err != nil {
		unavailable(w)
		return
	}
	writeJSON(w, map[string]int{"changed": changed, "skipped": len(tokens) - changed})
}

func (l *Library) applyTasks(ctx context.Context, action string, tokens []string) (int, error) {
	// Same order as Tick. No network or file operations under this lock.
	l.worker.Lock()
	defer l.worker.Unlock()
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback()
	p, _, _, err := policy(ctx, tx)
	if err != nil {
		return 0, err
	}
	changed := 0
	for _, token := range tokens {
		id, _, _ := strings.Cut(token, ":")
		if id == l.active[0] || id == l.active[1] {
			continue
		}
		var t taskRow
		var v Video
		err = tx.QueryRowContext(ctx, `SELECT c.id,c.original,c.mime,c.state,coalesce(a.target,?),coalesce(a.release,?),
    coalesce(a.error,''),coalesce(a.attempts,0),coalesce(a.due,0),h.video IS NOT NULL,c.has_cover`+taskSource+" WHERE c.id=?", p.Target, p.Release, id).
			Scan(&t.ID, &v.Title, &v.MIME, &t.State, &t.Target, &t.Release, &t.Error, &t.Attempts, &t.Due, &t.Paused, &t.HasCover)
		if errors.Is(err, sql.ErrNoRows) {
			continue
		}
		if err != nil {
			return 0, err
		}
		if t.token() != token || t.State == "remote" || t.State == "kept" || t.State == "mounted" {
			continue
		}
		v.ID = id
		switch {
		case action == "resume" && t.Paused:
			_, err = tx.ExecContext(ctx, "DELETE FROM archive_pauses WHERE video=?", id)
		case t.Paused:
			continue
		case action == "pause" && t.State != "local":
			_, err = tx.ExecContext(ctx, "INSERT INTO archive_pauses(video) VALUES(?)", id)
		case p.Mode == "off":
			continue
		case action == "queue" && t.State == "local":
			err = schedule(ctx, tx, v, p, true)
		case action == "queue" && t.State == "waiting" && t.Error == "":
			_, err = tx.ExecContext(ctx, "UPDATE archives SET state='queued',due=0 WHERE video=?", id)
		case action == "retry" && t.Error != "" && t.Due > 0:
			if (t.Error == "authorization" || t.Error == "limited") && t.Due > time.Now().Unix() {
				continue
			}
			// Keep verify, remote_id, missing evidence and release intent intact.
			_, err = tx.ExecContext(ctx, "UPDATE archives SET due=0 WHERE video=?", id)
		default:
			continue
		}
		if err != nil {
			return 0, err
		}
		changed++
	}
	if err = tx.Commit(); err != nil {
		return 0, err
	}
	if changed > 0 && action != "pause" {
		select {
		case l.wake <- struct{}{}:
		default:
		}
	}
	return changed, nil
}
