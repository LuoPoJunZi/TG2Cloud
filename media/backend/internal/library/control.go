package library

import (
	"context"
	"net/http"
	"strconv"
)

const controlSchema = `
CREATE TABLE IF NOT EXISTS art_config(id INTEGER PRIMARY KEY CHECK(id=1),daily INTEGER NOT NULL,capacity INTEGER NOT NULL,paused INTEGER NOT NULL,revision INTEGER NOT NULL);
INSERT OR IGNORE INTO art_config VALUES(1,256,128,0,1);
CREATE TABLE IF NOT EXISTS art_age(video TEXT PRIMARY KEY,created INTEGER NOT NULL);
INSERT OR IGNORE INTO art_age SELECT video,unixepoch() FROM art_jobs;
CREATE TRIGGER IF NOT EXISTS age_new AFTER INSERT ON art_jobs BEGIN
 INSERT OR REPLACE INTO art_age VALUES(NEW.video,unixepoch()); END;
CREATE TRIGGER IF NOT EXISTS age_removed AFTER DELETE ON art_jobs BEGIN DELETE FROM art_age WHERE video=OLD.video; END;
CREATE TABLE IF NOT EXISTS checks(name TEXT PRIMARY KEY REFERENCES drives(name) ON DELETE CASCADE,checked INTEGER NOT NULL,result TEXT NOT NULL,used INTEGER,available INTEGER);
CREATE TRIGGER IF NOT EXISTS forget_check AFTER DELETE ON drives BEGIN DELETE FROM checks WHERE name=OLD.name; END;
CREATE INDEX IF NOT EXISTS watched_by_video ON personal(video,watched);
PRAGMA user_version=12;`

const mib = 1 << 20

type controls struct {
	Daily, Capacity, Revision         int64
	Paused                            bool
	Disk, Memory, Limit, Used, Stored int64
	Reason                            string
}

func (c controls) DailyBytes() int64 { return c.Daily * mib }
func (c *controls) adjust() {
	c.Reason = ""
	c.Limit = c.Capacity * mib
	if c.Disk >= 0 {
		c.Limit = min(c.Limit, max(mib, c.Disk/20))
	}
	if c.Memory >= 0 {
		c.Limit = min(c.Limit, max(32*mib, c.Memory/4))
	}
	switch {
	case c.Paused:
		c.Reason = "已暂停"
	case c.Disk >= 0 && c.Disk < 512*mib:
		c.Reason = "磁盘空间不足"
	case c.Memory >= 0 && c.Memory < 256*mib:
		c.Reason = "可用内存不足"
	case c.Used > c.Daily*mib-artBlock:
		c.Reason = "今日额度已用完"
	case c.Stored >= c.Limit-artBlock:
		c.Reason = "缓存已满"
	}
}
func (l *Library) controls(ctx context.Context) (c controls, err error) {
	err = l.db.QueryRowContext(ctx, `SELECT daily,capacity,paused,revision,CASE WHEN day=unixepoch()/86400 THEN used ELSE 0 END,(SELECT coalesce(sum(bytes),0) FROM art_jobs) FROM art_config CROSS JOIN art_budget`).Scan(&c.Daily, &c.Capacity, &c.Paused, &c.Revision, &c.Used, &c.Stored)
	c.Disk, c.Memory = hostCapacity(l.files)
	c.adjust()
	return
}

type dashboard struct {
	Uploading int
	controls
	Local, Mounted, Waiting, Failed, Active, Drives, Problems int
	Bot                                                       telegramPage
	Ready, Pending, Partial, Retry, Evicted, Total            int
	Current, Notice                                           string
	Issues                                                    []issue
}
type issue struct{ ID, Title, Reason string }

func (l *Library) workload() (int, telegramPage) {
	l.worker.Lock()
	n := 0
	for _, id := range l.active {
		if id != "" {
			n++
		}
	}
	l.worker.Unlock()
	return n, l.panel.snapshot()
}
func (l *Library) overview(ctx context.Context) (*dashboard, error) {
	d := new(dashboard)
	var err error
	d.controls, err = l.controls(ctx)
	if err != nil {
		return nil, err
	}
	d.Bot = l.panel.snapshot()
	l.worker.Lock()
	active := l.active
	for _, id := range active {
		if id != "" {
			d.Active++
		}
	}
	for _, tracker := range l.meters {
		if tracker != nil {
			if stage, _ := tracker.Snapshot(); stage == "upload" {
				d.Uploading++
			}
		}
	}
	l.worker.Unlock()
	d.Current, _ = l.processing.Load().(string)
	err = l.db.QueryRowContext(ctx, `SELECT
 (SELECT count(*) FROM catalog WHERE state NOT IN ('mounted','remote')),
 (SELECT count(*) FROM catalog WHERE state='mounted'),
 (SELECT count(*) FROM archives a LEFT JOIN archive_pauses h ON h.video=a.video WHERE a.state IN ('queued','waiting','verify','cleanup') AND a.error='' AND h.video IS NULL AND a.video NOT IN (?,?)),
 (SELECT count(*) FROM archives WHERE error<>'' AND state NOT IN ('remote','kept')),
 (SELECT count(*) FROM drives),
 (SELECT count(*) FROM drives d LEFT JOIN checks c ON c.name=d.name LEFT JOIN mounts m ON m.target=d.name LEFT JOIN bindings b ON b.name=d.name LEFT JOIN vault v ON v.account=b.account WHERE c.result<>'正常' OR m.state='failed' OR v.retry<0)`, active[0], active[1]).Scan(&d.Local, &d.Mounted, &d.Waiting, &d.Failed, &d.Drives, &d.Problems)
	return d, err
}

const artFrom = ` FROM indexed_media i JOIN art_enabled e ON e.mount=i.mount
 JOIN videos v ON v.id=i.video LEFT JOIN art_jobs a ON a.video=i.video
 LEFT JOIN previews p ON p.video=i.video WHERE i.present=1 `
const incomplete = `(v.cover IS NULL OR v.duration_ms=0 OR p.clip IS NULL OR p.sheet IS NULL)`

func (l *Library) controlPage(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	d, err := l.overview(ctx)
	if err != nil {
		unavailable(w)
		return
	}
	err = l.db.QueryRowContext(ctx, `SELECT count(*),count(*) FILTER(WHERE a.video IS NULL OR a.due=1),count(*) FILTER(WHERE a.due>1),count(*) FILTER(WHERE a.due<0),count(*) FILTER(WHERE a.due=0 AND `+incomplete+")"+artFrom).Scan(&d.Total, &d.Pending, &d.Retry, &d.Evicted, &d.Partial)
	if err != nil {
		unavailable(w)
		return
	}
	d.Ready = d.Total - d.Pending - d.Retry - d.Evicted - d.Partial
	rows, err := l.db.QueryContext(ctx, `SELECT v.id,v.title,CASE WHEN a.due>1 THEN '探测失败' WHEN a.due<0 THEN '已回收' WHEN v.cover IS NULL THEN '缺封面' WHEN v.duration_ms=0 THEN '缺时长' WHEN p.clip IS NULL THEN '缺短片' ELSE '缺定位图' END`+artFrom+` AND a.due<>1 AND (a.due<>0 OR `+incomplete+`) ORDER BY a.due DESC,i.rowid DESC LIMIT 30`)
	if err != nil {
		unavailable(w)
		return
	}
	defer rows.Close()
	for rows.Next() {
		var x issue
		if rows.Scan(&x.ID, &x.Title, &x.Reason) != nil {
			unavailable(w)
			return
		}
		d.Issues = append(d.Issues, x)
	}
	if rows.Err() != nil {
		unavailable(w)
		return
	}
	d.Notice = map[string]string{"save": "设置已保存", "pause": "已暂停新任务，当前任务结束后生效", "resume": "已恢复调度", "clear": "已清理挂载预览", "retry": "已安排重试", "fill": "已安排补齐", "one": "已安排重新生成"}[r.URL.Query().Get("done")]
	l.render(w, r, listing{Admin: true, Control: d})
}

func (l *Library) changeControl(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	ctx := r.Context()
	f := r.PostForm
	rev, e := strconv.ParseInt(f.Get("revision"), 10, 64)
	if e != nil {
		http.Error(w, "请刷新页面", 400)
		return
	}
	op := f.Get("action")
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		unavailable(w)
		return
	}
	defer tx.Rollback()
	res, err := tx.ExecContext(ctx, "UPDATE art_config SET revision=revision+1 WHERE revision=?", rev)
	if err != nil {
		unavailable(w)
		return
	}
	if n, _ := res.RowsAffected(); n != 1 {
		http.Error(w, "设置已变化，请刷新", 409)
		return
	}
	switch op {
	case "save":
		daily, e1 := strconv.Atoi(f.Get("daily"))
		capacity, e2 := strconv.Atoi(f.Get("capacity"))
		if e1 != nil || e2 != nil || daily < 16 || daily > 4096 || capacity < 16 || capacity > 1024 {
			http.Error(w, "额度超出范围", 400)
			return
		}
		_, err = tx.ExecContext(ctx, "UPDATE art_config SET daily=?,capacity=?", daily, capacity)
	case "pause", "resume":
		_, err = tx.ExecContext(ctx, "UPDATE art_config SET paused=?", op == "pause")
	case "clear":
		if f.Get("confirm") != "yes" {
			http.Error(w, "请先确认清理", 400)
			return
		}
		_, err = tx.ExecContext(ctx, "UPDATE art_enabled SET token=lower(hex(randomblob(16)))")
		if err == nil {
			_, err = tx.ExecContext(ctx, "DELETE FROM art_jobs")
		}
		if err == nil {
			_, err = tx.ExecContext(ctx, "INSERT INTO art_jobs SELECT video,0,-unixepoch() FROM indexed_media JOIN art_enabled USING(mount) WHERE present=1")
		}
	case "one", "fill", "retry":
		cond := "a.due>1"
		var args []any
		if op == "one" {
			cond = "v.id=? AND a.due<>1 AND (a.due<>0 OR " + incomplete + ")"
			args = append(args, f.Get("video"))
		}
		if op == "fill" {
			cond = "(a.due<0 OR a.due=0 AND " + incomplete + ")"
		}
		// Retain usable derivatives until a replacement succeeds.
		res, err = tx.ExecContext(ctx, "UPDATE art_jobs SET due=1 WHERE video IN (SELECT v.id"+artFrom+" AND "+cond+")", args...)
		if err == nil && op == "one" {
			if n, _ := res.RowsAffected(); n == 0 {
				http.Error(w, "该项目已变化", 409)
				return
			}
		}
	default:
		http.Error(w, "无效操作", 400)
		return
	}
	if err != nil || tx.Commit() != nil {
		unavailable(w)
		return
	}
	http.Redirect(w, r, "/processing?done="+op, 303)
}

// Adapted from 91 generationsource/cache.go oldest-entry eviction
// 2aeceecb168892596025fbfe17f2dfb5de2bddb0, MIT (c) 2026 nianzhibai,
// ../drivelogin/LICENSE. Keep recent views and avoid regeneration loops.
func (l *Library) evict(ctx context.Context, limit int64) error {
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var stored int64
	if err = tx.QueryRowContext(ctx, "SELECT coalesce(sum(bytes),0) FROM art_jobs").Scan(&stored); err != nil {
		return err
	}
	if stored < limit-artBlock {
		return nil
	}
	rows, err := tx.QueryContext(ctx, `SELECT a.video,a.bytes FROM art_jobs a JOIN art_age h ON h.video=a.video
 WHERE a.bytes>0 AND a.due=0 AND h.created<unixepoch()-604800
 AND NOT EXISTS(SELECT 1 FROM personal WHERE video=a.video AND watched>=(unixepoch()-604800)*1000000)
 ORDER BY h.created,a.video LIMIT 32`)
	if err != nil {
		return err
	}
	defer rows.Close()
	var victims []string
	for stored >= limit-artBlock && rows.Next() {
		var id string
		var size int64
		if err = rows.Scan(&id, &size); err != nil {
			return err
		}
		victims = append(victims, id)
		stored -= size
	}
	if err = rows.Close(); err != nil {
		return err
	}
	if err = rows.Err(); err != nil {
		return err
	}
	for _, id := range victims {
		if _, err = tx.ExecContext(ctx, "DELETE FROM art_jobs WHERE video=?", id); err != nil {
			return err
		}
		if _, err = tx.ExecContext(ctx, "INSERT INTO art_jobs VALUES(?,0,-unixepoch())", id); err != nil {
			return err
		}
	}
	return tx.Commit()
}
