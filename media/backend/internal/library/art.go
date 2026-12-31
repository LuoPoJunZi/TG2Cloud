package library

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// Separate opt-in and accounting from archive policy and local previews.
// A new token invalidates running work even if the same alias is re-enabled.
const artSchema = `
CREATE TABLE IF NOT EXISTS art_enabled(mount TEXT PRIMARY KEY,token TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS art_jobs(video TEXT PRIMARY KEY,bytes INTEGER NOT NULL,due INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS art_budget(id INTEGER PRIMARY KEY CHECK(id=1),day INTEGER NOT NULL,used INTEGER NOT NULL);
INSERT OR IGNORE INTO art_budget VALUES(1,0,0);
CREATE TRIGGER IF NOT EXISTS forget_art AFTER DELETE ON art_jobs BEGIN
 UPDATE videos SET cover=NULL WHERE id=OLD.video;
 DELETE FROM previews WHERE video=OLD.video;
END;
PRAGMA user_version=11;`

// Run only after applying the complete snapshot in the same transaction.
func pruneArtwork(ctx context.Context, tx *sql.Tx, key string) error {
	_, err := tx.ExecContext(ctx, `DELETE FROM art_jobs WHERE video IN
 (SELECT video FROM indexed_media WHERE mount=? AND
 (present=0 OR NOT EXISTS(SELECT 1 FROM art_enabled WHERE mount=?)))`, key, key)
	return err
}

type artwork struct {
	Video
	cover, clip, sheet []byte
	retry              bool
}

// Reuse 91's teaser plan in preview.go. Try a middle frame for the
// thumbnail, then fall back to the already buffered start of the video.
// Adapted from nianzhibai/91 backend/internal/preview/ffmpeg.go thumbnailOffsets
// 2aeceecb168892596025fbfe17f2dfb5de2bddb0, MIT, (c) 2026 nianzhibai, ../drivelogin/LICENSE.
func (l *Library) generateArt(ctx context.Context, v Video, token string) (artwork, error) {
	j, tag, err := l.mountedJob(ctx, v)
	if err != nil {
		return artwork{}, err
	}
	r, err := l.connect(ctx, j.Drive)
	if err != nil {
		return artwork{}, err
	}
	r.etag = tag
	a := &artReader{ctx: ctx, l: l, job: j, source: r, token: token, blocks: make(map[int64][]byte)}
	path, closeRelay, err := a.serve()
	if err != nil {
		return artwork{}, err
	}
	defer closeRelay()
	l.processing.Store("提取信息 · " + v.Title)
	info, err := inspect(ctx, path)
	if err != nil {
		a.mu.Lock()
		defer a.mu.Unlock()
		if a.failed != nil {
			return artwork{}, classifyHTTP(a.failed)
		}
		return artwork{}, err
	}
	info.ID = v.ID
	out := artwork{Video: info}
	seconds := float64(info.Duration) / 1000
	if !v.HasCover {
		l.processing.Store("生成封面 · " + v.Title)
		out.cover = frame(ctx, path, seconds*.5, "scale=640:640:force_original_aspect_ratio=decrease")
		if len(out.cover) == 0 {
			out.cover = poster(ctx, path, 0)
		}
	}
	if seconds > 0 && ctx.Err() == nil {
		if !v.HasPreview {
			l.processing.Store("生成短片 · " + v.Title)
			out.clip = teaser(ctx, path, seconds)
		}
		if !v.HasSheet && ctx.Err() == nil {
			l.processing.Store("生成定位图 · " + v.Title)
			out.sheet = storyboard(ctx, path, seconds)
		}
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if errors.Is(ctx.Err(), context.DeadlineExceeded) && (a.failed == nil || errors.Is(a.failed, context.DeadlineExceeded)) {
		// Preserve completed work on a slow source. Never retain a partial
		// response on an object mismatch or an authorization error.
		out.retry = true
		return out, ctx.Err()
	}
	if a.failed != nil && !errors.Is(a.failed, errLimit) {
		return artwork{}, classifyHTTP(a.failed)
	}
	return out, nil
}

func (l *Library) saveArt(ctx context.Context, id, token string, out artwork) error {
	c, err := l.controls(ctx)
	if err != nil {
		return err
	}
	// An operator pause is not a failed video. Leave the job eligible on resume.
	if c.Paused {
		return nil
	}
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var current bool
	var left int64
	err = tx.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM indexed_media i JOIN art_enabled e ON e.mount=i.mount
 WHERE i.video=? AND i.present=1 AND e.token=?),min(?,(SELECT capacity*1048576 FROM art_config))-coalesce(sum(bytes),0) FROM art_jobs`, id, token, c.Limit).Scan(&current, &left)
	if err != nil {
		return err
	}
	if !current {
		return errScope
	}
	due := int64(0)
	var stored int64
	var cover, sheet, clip int64
	if err = tx.QueryRowContext(ctx, `SELECT coalesce(length(cover),0),coalesce(length(sheet),0),coalesce(length(clip),0) FROM videos LEFT JOIN previews ON video=id WHERE id=?`, id).Scan(&cover, &sheet, &clip); err != nil {
		return err
	}
	stored = cover + sheet + clip
	if out.Width == 0 || out.retry {
		due = time.Now().Add(24 * time.Hour).Unix()
	}
	if out.Width != 0 {
		for k, asset := range []*[]byte{&out.cover, &out.sheet, &out.clip} {
			if []int64{cover, sheet, clip}[k] > 0 {
				*asset = nil
				continue
			}
			size := int64(len(*asset))
			if size > left {
				*asset = nil
				continue
			}
			stored += size
			left -= size
		}
		if _, err = tx.ExecContext(ctx, `UPDATE videos SET width=?,height=?,codec=?,duration_ms=max(duration_ms,?),cover=coalesce(cover,?) WHERE id=?`, out.Width, out.Height, out.Codec, out.Duration, out.cover, id); err != nil {
			return err
		}
		if err = savePreview(ctx, tx, out.Video, out.clip, out.sheet); err != nil {
			return err
		}
	}
	if _, err = tx.ExecContext(ctx, "INSERT INTO art_jobs VALUES(?,?,?) ON CONFLICT(video) DO UPDATE SET bytes=excluded.bytes,due=excluded.due", id, stored, due); err != nil {
		return err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE art_age SET created=unixepoch() WHERE video=?", id); err != nil {
		return err
	}
	return tx.Commit()
}

// One background reader per service. No request handlers start a download.
func (l *Library) artNext(ctx context.Context) (bool, error) {
	c, err := l.controls(ctx)
	if err != nil {
		return false, err
	}
	if c.Reason == "缓存已满" {
		return false, l.evict(ctx, c.Limit)
	}
	if c.Reason != "" {
		return false, nil
	}
	var id, token string
	err = l.db.QueryRowContext(ctx, `SELECT i.video,e.token FROM art_enabled e
 JOIN indexed_media i ON e.mount=i.mount JOIN mounts m ON m.key=i.mount
 LEFT JOIN art_jobs a ON a.video=i.video
 LEFT JOIN (SELECT video,max(watched) last FROM personal WHERE watched>0 GROUP BY video) w ON w.video=i.video
 WHERE i.present=1 AND m.state='ready' AND (a.video IS NULL OR a.due>0 AND a.due<=unixepoch() OR a.due<0 AND w.last/1000000 > -a.due)
 ORDER BY coalesce(a.due=1,0) DESC,w.last DESC,i.rowid DESC LIMIT 1`).Scan(&id, &token)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	v, err := l.Get(ctx, id)
	if err != nil {
		return false, err
	}
	l.processing.Store(v.Title)
	defer l.processing.Store("")
	bounded, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	out, genErr := l.generateArt(bounded, v, token)
	if err = l.saveArt(ctx, id, token, out); err != nil {
		return false, err
	}
	return true, genErr
}

func (l *Library) artLoop(ctx context.Context) {
	for ctx.Err() == nil {
		busy, err := l.artNext(ctx)
		wait := 15 * time.Second
		if busy {
			wait = 5 * time.Second
			active, b := l.workload()
			if active > 0 || b.Online && (b.Active > 0 || b.Queued >= 10) {
				wait = 45 * time.Second
			}
		}
		if err != nil {
			wait = time.Minute
			if classifyHTTP(err) == errLimited {
				wait = 15 * time.Minute
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
	}
}
