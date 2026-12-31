package library

import (
	"database/sql"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestCatalogMigration(t *testing.T) {
	db, err := sql.Open("sqlite", ":memory:")
	must(t, err)
	defer db.Close()
	_, err = db.Exec(schema + archiveSchema + handoffSchema)
	must(t, err)
	id := strings.Repeat("a", 64)
	_, err = db.Exec("INSERT INTO videos VALUES(?,?,10,0,1,1,'vp8','video/webm',1,NULL)", id, "kept")
	must(t, err)
	_, err = db.Exec("INSERT INTO handoffs VALUES(?,?,?,?,?)", "r", id, "测试频道", "纪录片", "视频")
	must(t, err)
	must(t, initialize(db))
	must(t, initialize(db))
	lib := Library{db: db}
	rows, err := lib.List(t.Context(), "测试频道", 0)
	must(t, err)
	if len(rows) != 1 || rows[0].Category != "纪录片" || rows[0].Title != "kept" {
		t.Fatal(rows)
	}
}

func TestCatalogEdit(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
	v := importTest(t, l, newSample(t, "original.webm"))
	before := jobFor(t, l, v.ID)
	h := handler(t, l)
	_, err := l.db.Exec("UPDATE archives SET error='authorization',attempts=3 WHERE video=?", v.ID)
	must(t, err)
	if w := get(h, "/admin", ""); !strings.Contains(w.Body.String(), "授权异常 · 已失败 3 次") {
		t.Fatal("missing archive warning")
	}
	if w := get(h, "/", ""); strings.Contains(w.Body.String(), "授权异常") {
		t.Fatal("admin alert on home")
	}
	post := func(auth bool, site, rev, title, category string, want int) {
		t.Helper()
		f := url.Values{"revision": {rev}, "title": {title}, "category": {category}}
		req := httptest.NewRequest("POST", "/admin/"+v.ID, strings.NewReader(f.Encode()))
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		req.Header.Set("Sec-Fetch-Site", site)
		if auth {
			req.SetBasicAuth("admin", password)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		if w.Code != want {
			t.Fatalf("got %d want %d", w.Code, want)
		}
	}
	post(false, "same-origin", "0", "T", "C", 401)
	post(true, "cross-site", "0", "T", "C", 403)
	post(true, "", "0", "T", "C", 403)
	post(true, "same-origin", "0", "T", strings.Repeat("a", 1025), 400)
	post(true, "same-origin", "0", "T", "A\x00B", 400)
	post(true, "same-origin", "0", "<script>", "旅行 & 自然", 303)
	post(true, "same-origin", "0", "stale", "test", 409)
	if jobFor(t, l, v.ID).Name != before.Name {
		t.Fatal("archive renamed")
	}
	must(t, l.Close())
	l = openTest(t, root)
	h = handler(t, l)
	if raw, err := l.Get(t.Context(), v.ID); err != nil || raw != v {
		t.Fatal("import changed")
	}
	if w := get(h, "/admin", ""); !strings.Contains(w.Body.String(), "&lt;script&gt;") || strings.Contains(w.Body.String(), "<script>") {
		t.Fatal("unsafe title")
	}
	for _, path := range []string{"/admin", "/admin/" + v.ID} {
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest(http.MethodGet, path, nil))
		if w.Code != 401 {
			t.Fatal("admin accessible")
		}
	}
	for _, path := range []string{"/api/videos?sort=drop", "/?page=0", "/admin?sort=random"} {
		if get(h, path, "").Code != 400 {
			t.Fatal(path)
		}
	}
	for _, category := range []string{"旅行 & 自然", "别的"} {
		var out listing
		w := get(h, "/api/videos?q=original&sort=duration&category="+url.QueryEscape(category), "")
		must(t, json.Unmarshal(w.Body.Bytes(), &out))
		if (len(out.Items) == 1) != (category == "旅行 & 自然") {
			t.Fatal(out)
		}
	}
	post(true, "same-origin", "1", "", "", 303)
	if w := get(h, "/api/videos/"+v.ID, ""); !strings.Contains(w.Body.String(), "original.webm") || !strings.Contains(w.Body.String(), "本地导入") {
		t.Fatal(w.Body.String())
	}
}
