package library

import (
	"database/sql"
	"errors"
	"net/http"
	"strconv"
	"time"
)

// Account/video keys and idempotent reactions adapted from nianzhibai/91
// backend/internal/catalog/{schema.sql,video_reactions.go}, 2aeceecb168892596025fbfe17f2dfb5de2bddb0.
// Copyright (c) 2026 nianzhibai. MIT: ../drivelogin/LICENSE.
const personalSchema = `
CREATE TABLE IF NOT EXISTS personal (
 owner TEXT NOT NULL, video TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
 starred INTEGER NOT NULL DEFAULT 0, watched INTEGER NOT NULL DEFAULT 0,
 position INTEGER NOT NULL DEFAULT 0, finished INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(owner,video)
);
CREATE INDEX IF NOT EXISTS recent_history ON personal(owner,watched DESC) WHERE watched>0;
CREATE INDEX IF NOT EXISTS recent_favorites ON personal(owner,starred DESC) WHERE starred>0;
CREATE TABLE IF NOT EXISTS categories(name TEXT PRIMARY KEY NOT NULL);
CREATE TRIGGER IF NOT EXISTS discard_empty_personal AFTER UPDATE ON personal
 WHEN NEW.starred=0 AND NEW.watched=0 BEGIN
 DELETE FROM personal WHERE owner=NEW.owner AND video=NEW.video;
 END;
PRAGMA user_version=8;`

func viewWhere(view string) string {
	switch view {
	case "":
		return "1"
	case "favorites":
		return "p.starred>0"
	case "mounted":
		return "mount<>''"
	case "history":
		return "p.watched>0"
	case "continue":
		return "p.watched>0 AND p.position>0 AND p.finished=0"
	}
	return ""
}

const personalFields = ",coalesce(p.starred,0)>0,coalesce(p.watched,0),coalesce(p.position,0),coalesce(p.finished,0)"
const catalogFrom = " FROM catalog LEFT JOIN previews ON previews.video=catalog.id LEFT JOIN personal p ON p.video=catalog.id AND p.owner="

func (v Video) Percent() int64 {
	if v.Finished {
		return 100
	}
	if v.Duration <= 0 {
		return 0
	}
	return min(99, 100*v.Position/v.Duration)
}

func (l *Library) personal(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	f := r.PostForm
	owner := principal(r).Name
	// Stale pages must not write through a different signed-in browser session.
	if owner == "" || f.Get("owner") != owner {
		http.Error(w, "请刷新页面", 403)
		return
	}
	ctx := r.Context()
	id, action := r.PathValue("id"), f.Get("action")
	if !validID.MatchString(id) {
		http.NotFound(w, r)
		return
	}
	var duration int64
	err := l.db.QueryRowContext(ctx, "SELECT duration_ms FROM catalog WHERE id=?", id).Scan(&duration)
	if errors.Is(err, sql.ErrNoRows) {
		http.NotFound(w, r)
		return
	}
	if err != nil {
		unavailable(w)
		return
	}
	now := time.Now().UnixMicro()
	switch action {
	case "star":
		_, err = l.db.ExecContext(ctx, `INSERT INTO personal(owner,video,starred) VALUES(?,?,?)
   ON CONFLICT(owner,video) DO UPDATE SET starred=excluded.starred WHERE starred=0`, owner, id, now)
	case "unstar":
		_, err = l.db.ExecContext(ctx, "UPDATE personal SET starred=0 WHERE owner=? AND video=?", owner, id)
	case "forget":
		_, err = l.db.ExecContext(ctx, "UPDATE personal SET watched=0,position=0,finished=0 WHERE owner=? AND video=?", owner, id)
	case "progress", "ended":
		pos, e := strconv.ParseInt(f.Get("ms"), 10, 64)
		previous, pe := strconv.ParseInt(f.Get("previous"), 10, 64)
		if e != nil || pe != nil || previous < 0 || pos < 0 || pos > 1e13 || duration > 0 && pos > duration+2000 {
			http.Error(w, "进度无效", 400)
			return
		}
		finished := action == "ended"
		if finished || pos < 1000 {
			pos = 0
		} else if duration > 0 {
			pos = min(pos, duration-1)
		}
		// Compare and swap prevents a late pause event from restoring cleared
		// history or overwriting progress recorded on another device.
		var result sql.Result
		if previous == 0 {
			result, err = l.db.ExecContext(ctx, `INSERT INTO personal(owner,video,position,watched,finished) VALUES(?,?,?,?,?)
   ON CONFLICT(owner,video) DO UPDATE SET watched=excluded.watched,position=excluded.position,finished=excluded.finished WHERE watched=0`, owner, id, pos, now, finished)
		} else {
			now = max(now, previous+1)
			result, err = l.db.ExecContext(ctx, `UPDATE personal SET position=?,watched=?,finished=? WHERE owner=? AND video=? AND watched=?`, pos, now, finished, owner, id, previous)
		}
		if err == nil {
			if n, e := result.RowsAffected(); e != nil || n != 1 {
				http.Error(w, "进度已变化，请刷新页面", 409)
				return
			}
			writeJSON(w, map[string]int64{"watched": now})
			return
		}
	default:
		http.Error(w, "无效操作", 400)
		return
	}
	if err != nil {
		unavailable(w)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

func (l *Library) clearHistory(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	owner := principal(r).Name
	if owner == "" || r.PostForm.Get("owner") != owner || r.PostForm.Get("confirm") != "clear" {
		http.Error(w, "请确认清空历史", 400)
		return
	}
	if _, err := l.db.ExecContext(r.Context(), "UPDATE personal SET watched=0,position=0,finished=0 WHERE owner=? AND watched>0", owner); err != nil {
		unavailable(w)
		return
	}
	http.Redirect(w, r, "/?view=history", 303)
}
