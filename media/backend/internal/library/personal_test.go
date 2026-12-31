package library

import (
	"encoding/json"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"testing"
)

func requestAs(t *testing.T, l *Library, u identity, path, form string, code int) string {
	t.Helper()
	method := "GET"
	if form != "" {
		method = "POST"
	}
	r := httptest.NewRequest(method, path, strings.NewReader(form))
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	w := httptest.NewRecorder()
	l.routes().ServeHTTP(w, asUser(r, u))
	if w.Code != code {
		t.Fatalf("%s %s got %d expected %d: %s", method, path, w.Code, code, w.Body.String())
	}
	return w.Body.String()
}

func TestPersonalIsolation(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	v := importTest(t, l, newSample(t, "sample.webm"))
	alice := identity{Name: "alice", Role: "viewer"}
	bob := identity{Name: "bob", Role: "admin"}
	endpoint := "/personal/" + v.ID
	post := func(u identity, s string, status int) string {
		return requestAs(t, l, u, endpoint, "owner="+u.Name+"&action="+s, status)
	}
	detail := func(u identity) Video {
		var out Video
		must(t, json.Unmarshal([]byte(requestAs(t, l, u, "/api/videos/"+v.ID, "", 200)), &out))
		return out
	}
	for _, path := range []string{endpoint, "/history/clear", "/categories"} {
		r := httptest.NewRequest("POST", path, nil)
		r.Header.Set("Sec-Fetch-Site", "cross-site")
		w := httptest.NewRecorder()
		l.routes().ServeHTTP(w, asUser(r, bob))
		if w.Code != 403 {
			t.Fatal("cross-site request accepted")
		}
	}
	requestAs(t, l, bob, endpoint, "owner=alice&action=star", 403)
	requestAs(t, l, alice, "/api/videos?view=other", "", 400)
	post(alice, "star", 204)
	post(alice, "star", 204)
	post(alice, "progress&ms=90000&previous=0", 400)
	post(alice, "progress&ms=1700&previous=0", 200)
	post(alice, "progress&ms=2400&previous=0", 409)
	a := detail(alice)
	if !a.Starred || a.Position != 1700 || a.Watched == 0 || a.Finished {
		t.Fatal(a)
	}
	if b := detail(bob); b.Starred || b.Watched != 0 || b.Position != 0 {
		t.Fatal("leaked to admin")
	}
	for _, view := range []string{"favorites", "history", "continue"} {
		path := "/api/videos?view=" + view + "&q=sample"
		if !strings.Contains(requestAs(t, l, alice, path, "", 200), v.ID) || strings.Contains(requestAs(t, l, bob, path, "", 200), v.ID) {
			t.Fatal("bad scope", view)
		}
	}
	must(t, l.Close())
	l = openTest(t, root)
	if detail(alice) != a {
		t.Fatal("lost on reopen")
	}
	post(bob, "progress&ms=1500&previous=0", 200)
	post(alice, "ended&ms=3000&previous="+strconv.FormatInt(a.Watched, 10), 200)
	a = detail(alice)
	if !a.Finished || a.Position != 0 || !a.Starred || strings.Contains(requestAs(t, l, alice, "/api/videos?view=continue", "", 200), v.ID) {
		t.Fatal("ended")
	}
	requestAs(t, l, alice, "/history/clear", "owner=alice&confirm=clear", 303)
	post(alice, "progress&ms=1600&previous="+strconv.FormatInt(a.Watched, 10), 409)
	if !detail(alice).Starred || detail(alice).Watched != 0 || detail(bob).Position != 1500 {
		t.Fatal("clear crossed scope")
	}
	post(alice, "unstar", 204)
	post(bob, "forget", 204)
	var count int
	must(t, l.db.QueryRow("SELECT count(*) FROM personal").Scan(&count))
	if count != 0 {
		t.Fatal("empty records retained")
	}
}

func TestCategoryTransactions(t *testing.T) {
	l := openTest(t, t.TempDir())
	dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
	a := importTest(t, l, newSample(t, "first.webm"))
	b := importTest(t, l, newSample(t, "second.mp4"))
	job := jobFor(t, l, a.ID)
	u := identity{Name: "ed", Role: "editor"}
	viewer := identity{Name: "reader", Role: "viewer"}
	requestAs(t, l, viewer, "/categories", "", 403)
	requestAs(t, l, viewer, "/categories", "action=create&name=bad", 403)
	requestAs(t, l, u, "/admin/"+a.ID, "title=custom&category=&revision=0", 303)
	change := func(action, old, name string, count, code int) {
		form := url.Values{"action": {action}, "old": {old}, "name": {name}, "count": {strconv.Itoa(count)}}
		requestAs(t, l, u, "/categories", form.Encode(), code)
	}
	change("create", "", "Travel", 0, 303)
	change("create", "", "Travel", 0, 409)
	change("remove", "本地导入", "", 2, 409)
	change("rename", "本地导入", "Travel", 2, 409)
	change("rename", "本地导入", "Nature", 1, 409)
	change("rename", "本地导入", "Nature", 2, 303)
	change("merge", "Nature", "Travel", 2, 303)
	requestAs(t, l, u, "/admin/"+a.ID, "title=stale&category=&revision=1", 409)
	rows, err := l.browse(t.Context(), listing{Category: "Travel"}, 0)
	must(t, err)
	if len(rows) != 2 || jobFor(t, l, a.ID) != job {
		t.Fatal("wrong count or moved file")
	}
	for _, v := range rows {
		if v.ID == a.ID && v.Title != "custom" || v.ID == b.ID && v.Title != b.Title {
			t.Fatal("title changed")
		}
	}
	change("create", "", "empty", 0, 303)
	change("remove", "empty", "", 0, 303)
	if strings.Contains(requestAs(t, l, u, "/categories", "", 200), "value=\"empty\"") {
		t.Fatal("empty category still listed")
	}
}

func TestPersonalMigration(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	v := importTest(t, l, newSample(t, "legacy.webm"))
	_, err := l.db.Exec("DROP TABLE personal;DROP TABLE categories;PRAGMA user_version=7")
	must(t, err)
	must(t, l.Close())
	l = openTest(t, root)
	must(t, initialize(l.db))
	if got, err := l.Get(t.Context(), v.ID); err != nil || got != v {
		t.Fatal("media changed during migration")
	}
	var ver int
	must(t, l.db.QueryRow("PRAGMA user_version").Scan(&ver))
	if ver != 13 {
		t.Fatal(ver)
	}
}
