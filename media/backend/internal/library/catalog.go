package library

import (
	"context"
	"database/sql"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Keep the import name immutable: archive jobs derive their object names from it.
const catalogSchema = `
CREATE TABLE labels(
 video TEXT PRIMARY KEY REFERENCES videos(id), title TEXT NOT NULL,
 category TEXT NOT NULL, revision INTEGER NOT NULL
);
PRAGMA user_version=4;`

const mountedCatalog = `DROP VIEW IF EXISTS catalog;
CREATE VIEW catalog AS
 SELECT v.id, v.title original, coalesce(nullif(m.title,''),v.title) title,
 v.bytes,v.duration_ms,v.width,v.height,v.codec,v.mime,v.created_at,v.cover IS NOT NULL has_cover,
 coalesce(nullif(m.category,''),i.category,(SELECT coalesce(nullif(folder,''),source)
 FROM handoffs WHERE video=v.id ORDER BY rowid LIMIT 1),'本地导入') category,
 CASE WHEN i.video IS NOT NULL THEN 'mounted' ELSE coalesce(a.state,'local') END state, coalesce(m.revision,0) revision,
 coalesce(i.path,'') AS directory,coalesce(d.target,'') AS mount
 FROM videos v LEFT JOIN labels m ON m.video=v.id LEFT JOIN archives a ON a.video=v.id
 LEFT JOIN indexed_media i ON i.video=v.id LEFT JOIN mounts d ON d.key=i.mount
 WHERE i.video IS NULL OR (i.present=1 AND d.state!='off');`

const displayFields = "id,title,bytes,duration_ms,width,height,codec,mime,created_at,has_cover,category,state,revision" + extras

type category struct {
	Name  string
	Count int
}

type delay struct {
	ID, Title, Reason string
	Attempts          int
}

func (l *Library) delays(ctx context.Context) ([]delay, error) {
	rows, err := l.db.QueryContext(ctx, `SELECT c.id,c.title,a.error,a.attempts FROM archives a JOIN catalog c ON c.id=a.video
	WHERE a.error!='' AND a.state IN ('queued','verify','cleanup') ORDER BY a.due,c.id LIMIT 10`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var items []delay
	for rows.Next() {
		var d delay
		var code string
		if err = rows.Scan(&d.ID, &d.Title, &code, &d.Attempts); err != nil {
			return nil, err
		}
		d.Reason = map[string]string{"limited": "网盘限流", "authorization": "授权异常", "verification": "核验未通过", "missing": "远端文件缺失", "local": "本地文件异常"}[code]
		if d.Reason == "" {
			d.Reason = "传输异常"
		}
		items = append(items, d)
	}
	return items, rows.Err()
}

func readDisplay(row interface{ Scan(...any) error }) (v Video, err error) {
	err = row.Scan(&v.ID, &v.Title, &v.Size, &v.Duration, &v.Width, &v.Height, &v.Codec, &v.MIME, &v.Created, &v.HasCover, &v.Category, &v.State, &v.Revision, &v.HasPreview, &v.HasSheet, &v.FPS, &v.BitRate, &v.Audio, &v.Channels, &v.Hz, &v.Starred, &v.Watched, &v.Position, &v.Finished)
	return
}
func (l *Library) categories(ctx context.Context, p *listing) error {
	query := "SELECT category,count(*) AS n FROM catalog"
	var args []any
	if p.View == "mounted" {
		query += " WHERE " + viewWhere(p.View)
	} else if p.View != "" {
		query += " JOIN personal p ON p.video=catalog.id AND p.owner=? WHERE " + viewWhere(p.View)
		args = append(args, p.User.Name)
	}
	if p.Mount != "" {
		query += " AND mount=?"
		args = append(args, p.Mount)
	}
	query += " GROUP BY category"
	if p.Admin {
		query = "SELECT category,max(n) AS n FROM (" + query + " UNION ALL SELECT name,0 FROM categories) GROUP BY category"
	}
	rows, err := l.db.QueryContext(ctx, query+" ORDER BY n DESC,category", args...)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var c category
		if err = rows.Scan(&c.Name, &c.Count); err != nil {
			return err
		}
		p.Total += c.Count
		p.Categories = append(p.Categories, c)
	}
	return rows.Err()
}
func (l *Library) display(w http.ResponseWriter, r *http.Request) (Video, bool) {
	v, err := readDisplay(l.db.QueryRowContext(r.Context(), "SELECT "+displayFields+personalFields+catalogFrom+"? WHERE id=?", principal(r).Name, r.PathValue("id")))
	if errors.Is(err, sql.ErrNoRows) {
		http.NotFound(w, r)
	} else if err != nil {
		unavailable(w)
	}
	return v, err == nil
}
func (l *Library) edit(w http.ResponseWriter, r *http.Request) {
	if v, ok := l.display(w, r); ok {
		l.render(w, r, listing{Admin: true, Edit: true, Current: &v})
	}
}

func (l *Library) save(w http.ResponseWriter, r *http.Request) {
	// Basic auth is ambient in browsers. Require positive same-origin evidence.
	if !sameSite(r) {
		http.Error(w, "Forbidden", 403)
		return
	}
	id := r.PathValue("id")
	if !validID.MatchString(id) {
		http.NotFound(w, r)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 16384)
	if r.ParseForm() != nil {
		http.Error(w, "表单无效", 400)
		return
	}
	f := r.PostForm
	rev, err := strconv.Atoi(f.Get("revision"))
	title, cat := strings.TrimSpace(f.Get("title")), strings.TrimSpace(f.Get("category"))
	if err != nil || rev < 0 || len(f["title"]) != 1 || len(f["category"]) != 1 || len(f["revision"]) != 1 ||
		!utf8.ValidString(title+cat) || strings.IndexFunc(title+cat, unicode.IsControl) >= 0 || len(title) > 1024 || len(cat) > 1024 {
		http.Error(w, "请检查片名和分类，单项限 1024 字节，不可包含控制字符。", 400)
		return
	}
	res, err := l.db.ExecContext(r.Context(), `INSERT INTO labels(video,title,category,revision)
 SELECT id,?1,?2,revision+1 FROM catalog WHERE id=?3 AND revision=?4
 ON CONFLICT(video) DO UPDATE SET title=excluded.title,category=excluded.category,revision=excluded.revision`, title, cat, id, rev)
	if err != nil {
		unavailable(w)
		return
	}
	if n, e := res.RowsAffected(); e != nil || n != 1 {
		http.Error(w, "记录已变化，请返回并刷新后再保存。", 409)
		return
	}
	http.Redirect(w, r, "/admin?saved=1", http.StatusSeeOther)
}
