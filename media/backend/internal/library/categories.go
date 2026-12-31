package library

import (
	"net/http"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

func (l *Library) manageCategories(w http.ResponseWriter, r *http.Request) {
	l.render(w, r, listing{Admin: true, Organize: true, Saved: r.URL.Query().Get("saved") == "1"})
}

// Use an explicit merge instead of silently combining two existing labels.
// The archive name, original title and Telegram receipt remain immutable.
func (l *Library) changeCategory(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	f := r.PostForm
	name := strings.TrimSpace(f.Get("name"))
	old, action := f.Get("old"), f.Get("action")
	if action != "remove" && (name == "" || len(name) > 1024 || !utf8.ValidString(name) || strings.IndexFunc(name, unicode.IsControl) >= 0) {
		http.Error(w, "请填写有效分类名", 400)
		return
	}
	ctx := r.Context()
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		unavailable(w)
		return
	}
	defer tx.Rollback()
	const exists = "SELECT EXISTS(SELECT 1 FROM categories WHERE name=?1 UNION ALL SELECT 1 FROM catalog WHERE category=?1)"
	var taken bool
	if err = tx.QueryRowContext(ctx, exists, name).Scan(&taken); err != nil {
		unavailable(w)
		return
	}
	if action != "create" {
		var count int
		var known bool
		if tx.QueryRowContext(ctx, exists, old).Scan(&known) != nil || tx.QueryRowContext(ctx, "SELECT count(*) FROM catalog WHERE category=?", old).Scan(&count) != nil {
			unavailable(w)
			return
		}
		if !known || old == "" || strconv.Itoa(count) != f.Get("count") {
			http.Error(w, "分类已变化，请刷新后重试", 409)
			return
		}
		if action == "remove" && count != 0 {
			http.Error(w, "只能删除空分类", 409)
			return
		}
	}
	switch action {
	case "create", "rename", "merge":
		if (action == "merge") != taken || old == name {
			http.Error(w, "请检查分类是否重名，合并时请选择其他已有分类", 409)
			return
		}
		if !taken {
			_, err = tx.ExecContext(ctx, "INSERT INTO categories(name) VALUES(?)", name)
		}
		if err == nil && action != "create" {
			_, err = tx.ExecContext(ctx, `INSERT INTO labels(video,title,category,revision)
    SELECT id,'',?,revision+1 FROM catalog WHERE category=?
    ON CONFLICT(video) DO UPDATE SET category=excluded.category,revision=excluded.revision`, name, old)
		}
	case "remove":
	default:
		http.Error(w, "操作无效", 400)
		return
	}
	if err == nil && action != "create" {
		_, err = tx.ExecContext(ctx, "DELETE FROM categories WHERE name=?", old)
	}
	if err != nil || tx.Commit() != nil {
		unavailable(w)
		return
	}
	http.Redirect(w, r, "/categories?saved=1", 303)
}
