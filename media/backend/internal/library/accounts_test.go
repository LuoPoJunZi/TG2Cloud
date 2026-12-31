package library

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestAccess(t *testing.T) {
	l := openTest(t, t.TempDir())
	v := importTest(t, l, newSample(t, "course.webm"))
	site, err := l.PublicHandler("media.test", password)
	must(t, err)
	call := func(path string, form url.Values, c *http.Cookie, siteHeader string, want int) *httptest.ResponseRecorder {
		t.Helper()
		method := "GET"
		if form != nil {
			method = "POST"
		}
		r := httptest.NewRequest(method, "https://media.test"+path, strings.NewReader(form.Encode()))
		r.SetBasicAuth("admin", password)
		if c != nil {
			r.AddCookie(c)
		}
		r.Header.Set("Sec-Fetch-Site", siteHeader)
		r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		w := httptest.NewRecorder()
		site.ServeHTTP(w, r)
		if w.Code != want {
			t.Fatalf("%s %s got %d want %d", method, path, w.Code, want)
		}
		return w
	}
	login := func(name, pass string) *http.Cookie {
		t.Helper()
		w := call("/login", url.Values{"name": {name}, "password": {pass}}, nil, "same-origin", 303)
		c := w.Result().Cookies()[0]
		if !c.Secure || !c.HttpOnly || c.Path != "/" || c.MaxAge <= 0 || c.Domain != "" {
			t.Fatal("cookie attributes")
		}
		return c
	}
	for _, path := range []string{"/play/" + v.ID, "/cover/" + v.ID, "/api/videos", "/api/videos/" + v.ID, "/api/archive", "/health"} {
		call(path, nil, nil, "", 401)
	}
	call("/internal/ready", nil, nil, "", 404)
	call("/internal/ingest", url.Values{}, nil, "same-origin", 404)
	call("/internal/telegram", url.Values{}, nil, "same-origin", 404)
	call("/login", url.Values{}, nil, "cross-site", 403)
	owner := login("admin", password)
	create := url.Values{"name": {"member"}, "role": {"viewer"}, "revision": {"0"}, "password": {"pass-for-test-member"}}
	call("/accounts", create, owner, "cross-site", 403)
	call("/accounts", create, owner, "same-origin", 303)
	call("/accounts", create, owner, "same-origin", 409)
	guest := login("member", "pass-for-test-member")
	call("/telegram", nil, guest, "", 403)
	call("/telegram", url.Values{"action": {"start"}}, guest, "same-origin", 403)
	for _, path := range []string{"/admin", "/admin/" + v.ID, "/accounts", "/api/archive", "/tasks", "/api/tasks", "/health", "/admin%2F" + v.ID} {
		if strings.Contains(path, "%2F") {
			call(path, nil, guest, "", 404)
			continue
		}
		call(path, nil, guest, "", 403)
	}
	call("/accounts", create, guest, "same-origin", 403)
	call("/admin/"+v.ID, url.Values{}, guest, "same-origin", 403)
	for _, path := range []string{"/", "/watch/" + v.ID, "/play/" + v.ID, "/cover/" + v.ID, "/api/videos", "/api/videos/" + v.ID} {
		call(path, nil, guest, "", 200)
	}
	create.Set("role", "admin")
	create.Set("revision", "1")
	call("/accounts", create, owner, "same-origin", 400)
	create.Set("role", "editor")
	create.Set("password", "")
	call("/accounts", create, owner, "same-origin", 303)
	call("/api/videos", nil, guest, "", 401)
	editor := login("member", "pass-for-test-member")
	call("/telegram", nil, editor, "", 403)
	call("/telegram", url.Values{"action": {"start"}}, editor, "same-origin", 403)
	call("/admin", nil, editor, "", 200)
	call("/admin/"+v.ID, url.Values{"title": {"updated"}, "category": {"lessons"}, "revision": {"0"}}, editor, "same-origin", 303)
	call("/accounts", nil, editor, "", 403)
	call("/api/archive", nil, editor, "", 403)
	call("/tasks", nil, editor, "", 403)
	call("/api/tasks", url.Values{"action": {"retry"}}, editor, "same-origin", 403)
	create.Set("revision", "2")
	create.Set("password", "new-test-password-2")
	call("/accounts", create, owner, "same-origin", 303)
	call("/play/"+v.ID, nil, editor, "", 401)
	call("/login", url.Values{"name": {"member"}, "password": {"pass-for-test-member"}}, nil, "same-origin", 401)
	editor = login("member", "new-test-password-2")
	create.Set("revision", "3")
	create.Set("role", "disabled")
	create.Set("password", "")
	call("/accounts", create, owner, "same-origin", 303)
	call("/api/videos", nil, editor, "", 401)
	call("/login", url.Values{"name": {"member"}, "password": {"new-test-password-2"}}, nil, "same-origin", 401)
	call("/logout", url.Values{}, owner, "same-origin", 303)
	call("/api/videos", nil, owner, "", 401)
	for range 7 {
		call("/login", url.Values{}, nil, "same-origin", 401)
	}
	call("/login", url.Values{}, nil, "same-origin", 429)
}

func TestSameSiteReverseProxyTrustsOnlyLoopback(t *testing.T) {
	request := httptest.NewRequest("POST", "http://media.test/accounts", nil)
	request.RemoteAddr = "127.0.0.1:40123"
	request.Header.Set("Sec-Fetch-Site", "same-origin")
	request.Header.Set("Origin", "https://media.test")
	request.Header.Set("X-Forwarded-Proto", "https")
	if !sameSite(request) {
		t.Fatal("loopback Nginx HTTPS marker was rejected")
	}
	request.RemoteAddr = "203.0.113.10:40123"
	if sameSite(request) {
		t.Fatal("forwarded HTTPS marker from a non-loopback peer was trusted")
	}
}

func TestMemberMigration(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	v := importTest(t, l, newSample(t, "lesson.mp4"))
	_, err := l.db.Exec("DROP TABLE members;PRAGMA user_version=4")
	must(t, err)
	must(t, l.Close())
	l = openTest(t, root)
	got, e := l.Get(t.Context(), v.ID)
	if e != nil || got != v {
		t.Fatal("video changed during migration")
	}
	var n int
	must(t, l.db.QueryRow("SELECT count(*) FROM members").Scan(&n))
	if n != 0 {
		t.Fatal("unexpected default accounts")
	}
}
