package library

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"testing"
)

func webRequest(t *testing.T, h http.Handler, method, path string, form url.Values, cookie *http.Cookie) *httptest.ResponseRecorder {
	t.Helper()
	var body *strings.Reader
	if form == nil {
		body = strings.NewReader("")
	} else {
		body = strings.NewReader(form.Encode())
	}
	r := httptest.NewRequest(method, "https://media.test"+path, body)
	r.RemoteAddr = "127.0.0.1:1234"
	r.Header.Set("X-Forwarded-Proto", "https")
	if form != nil {
		r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	if cookie != nil {
		r.AddCookie(cookie)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	return w
}

func loginWeb(t *testing.T, h http.Handler, name, password string) *http.Cookie {
	t.Helper()
	w := webRequest(t, h, http.MethodPost, "/login", url.Values{"name": {name}, "password": {password}}, nil)
	if w.Code != http.StatusSeeOther {
		t.Fatalf("login status=%d body=%s", w.Code, w.Body.String())
	}
	cookies := w.Result().Cookies()
	if len(cookies) != 1 {
		t.Fatalf("login cookies=%d", len(cookies))
	}
	return cookies[0]
}

func setupPost(t *testing.T, h http.Handler, cookie *http.Cookie, form url.Values) *httptest.ResponseRecorder {
	t.Helper()
	return webRequest(t, h, http.MethodPost, "/setup", form, cookie)
}

func TestWebSetupOnboarding(t *testing.T) {
	t.Setenv("TG2CLOUD_MEDIA_PASSWORD", "")
	t.Setenv("TG2CLOUD_MEDIA_ONBOARDING", "1")
	l := openTest(t, t.TempDir())
	h, err := l.PublicHandler("media.test", "")
	if err != nil {
		t.Fatal(err)
	}
	if w := webRequest(t, h, http.MethodGet, "/", nil, nil); w.Code != http.StatusOK || !strings.Contains(w.Body.String(), "创建管理员") || !strings.Contains(w.Body.String(), "background:linear-gradient") {
		t.Fatalf("onboarding page status=%d", w.Code)
	}
	password := "pass1234"
	if w := webRequest(t, h, http.MethodPost, "/", url.Values{"name": {"admin"}, "password": {password}, "confirm": {password}}, nil); w.Code != http.StatusSeeOther || !strings.HasPrefix(w.Header().Get("Location"), "/login") {
		t.Fatalf("admin setup status=%d location=%s", w.Code, w.Header().Get("Location"))
	}
	if w := webRequest(t, h, http.MethodGet, "/setup", nil, nil); w.Code != http.StatusSeeOther || w.Header().Get("Location") != "/login" {
		t.Fatalf("unauthed setup status=%d location=%s", w.Code, w.Header().Get("Location"))
	}
	cookie := loginWeb(t, h, "admin", password)
	if w := webRequest(t, h, http.MethodGet, "/setup", nil, cookie); w.Code != http.StatusOK {
		t.Fatalf("authenticated setup status=%d", w.Code)
	}
	if w := setupPost(t, h, cookie, url.Values{"action": {"bot"}, "api_id": {"123"}, "api_hash": {"hash123"}, "bot_token": {"123:token_value"}, "admin_id": {"456"}}); w.Code != http.StatusSeeOther {
		t.Fatalf("bot setup status=%d", w.Code)
	}
	config, err := os.ReadFile(l.botConfigPath())
	if err != nil || !strings.Contains(string(config), "123:token_value") {
		t.Fatal("bot config was not saved")
	}
	if w := setupPost(t, h, cookie, url.Values{"action": {"listener_start"}, "phone": {"+8613812345678"}}); w.Code != http.StatusSeeOther {
		t.Fatalf("listener start status=%d", w.Code)
	}
	if got := l.listenerState(); got != "requested" {
		t.Fatalf("listener state=%q", got)
	}
	if w := setupPost(t, h, cookie, url.Values{"action": {"listener_code"}, "code": {"123456"}}); w.Code != http.StatusSeeOther {
		t.Fatalf("listener code status=%d", w.Code)
	}
	if got := l.listenerState(); got != "code_required" {
		t.Fatalf("listener code state=%q", got)
	}
	if w := setupPost(t, h, cookie, url.Values{"action": {"complete"}}); w.Code != http.StatusSeeOther {
		t.Fatalf("complete status=%d", w.Code)
	}
	done, err := l.setupComplete(t.Context())
	if err != nil || !done {
		t.Fatalf("setup completion=%v err=%v", done, err)
	}
}

func TestWebAdminPasswordOnboarding(t *testing.T) {
	t.Setenv("TG2CLOUD_MEDIA_PASSWORD", "")
	t.Setenv("TG2CLOUD_MEDIA_ONBOARDING", "1")
	l := openTest(t, t.TempDir())
	h, err := l.Handler("")
	if err != nil {
		t.Fatal(err)
	}
	// The loopback handler models the Nginx hop used by the proxy deployment.
	get := func(path string, cookie *http.Cookie) *httptest.ResponseRecorder {
		r := httptest.NewRequest("GET", "https://media.test"+path, nil)
		r.RemoteAddr = "127.0.0.1:1234"
		r.Header.Set("X-Forwarded-Proto", "https")
		if cookie != nil {
			r.AddCookie(cookie)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	if w := get("/", nil); w.Code != http.StatusOK || !strings.Contains(w.Body.String(), "创建管理员") {
		t.Fatalf("initial setup status=%d", w.Code)
	}
	password := "shortpass"
	form := url.Values{"name": {"owner"}, "password": {password}, "confirm": {password}}
	r := httptest.NewRequest("POST", "https://media.test/", strings.NewReader(form.Encode()))
	r.RemoteAddr = "127.0.0.1:1234"
	r.Header.Set("X-Forwarded-Proto", "https")
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != http.StatusSeeOther {
		t.Fatalf("save admin status=%d", w.Code)
	}
	if w := get("/", nil); w.Code != http.StatusSeeOther || w.Header().Get("Location") != "/login" {
		t.Fatalf("configured root status=%d location=%s", w.Code, w.Header().Get("Location"))
	}
	if w := get("/setup", nil); w.Code != http.StatusSeeOther || w.Header().Get("Location") != "/login" {
		t.Fatalf("unauthed setup status=%d location=%s", w.Code, w.Header().Get("Location"))
	}
	cookie := loginWeb(t, h, "owner", password)
	if w := get("/setup", cookie); w.Code != http.StatusOK {
		t.Fatalf("saved admin status=%d", w.Code)
	}
	updated := "updated8"
	if w := setupPost(t, h, cookie, url.Values{"action": {"admin"}, "name": {"owner"}, "password": {updated}, "confirm": {updated}}); w.Code != http.StatusSeeOther {
		t.Fatalf("admin update status=%d", w.Code)
	}
	if _, _, configured, err := l.adminCredential(t.Context()); err != nil || !configured {
		t.Fatalf("credential configured=%v err=%v", configured, err)
	}
	if w := webRequest(t, h, http.MethodPost, "/login", url.Values{"name": {"admin"}, "password": {updated}}, nil); w.Code != http.StatusUnauthorized {
		t.Fatalf("legacy admin login status=%d", w.Code)
	}
}

func TestWebLocalHTTPOnboarding(t *testing.T) {
	t.Setenv("TG2CLOUD_MEDIA_PASSWORD", "")
	t.Setenv("TG2CLOUD_MEDIA_ONBOARDING", "1")
	l := openTest(t, t.TempDir())
	h, err := l.Handler("")
	if err != nil {
		t.Fatal(err)
	}
	request := func(method, path string, form url.Values, cookie *http.Cookie) *httptest.ResponseRecorder {
		var body *strings.Reader
		if form == nil {
			body = strings.NewReader("")
		} else {
			body = strings.NewReader(form.Encode())
		}
		r := httptest.NewRequest(method, "http://127.0.0.1"+path, body)
		r.RemoteAddr = "127.0.0.1:1234"
		r.Header.Set("Sec-Fetch-Site", "same-origin")
		if form != nil {
			r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		}
		if cookie != nil {
			r.AddCookie(cookie)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	if w := request(http.MethodGet, "/", nil, nil); w.Code != http.StatusOK {
		t.Fatalf("local onboarding status=%d", w.Code)
	}
	password := "localpass"
	if w := request(http.MethodPost, "/", url.Values{"name": {"admin"}, "password": {password}, "confirm": {password}}, nil); w.Code != http.StatusSeeOther {
		t.Fatalf("local admin setup status=%d", w.Code)
	}
	w := request(http.MethodPost, "/login", url.Values{"name": {"admin"}, "password": {password}}, nil)
	cookies := w.Result().Cookies()
	if w.Code != http.StatusSeeOther || len(cookies) != 1 || cookies[0].Secure || cookies[0].Name != localSessionName {
		t.Fatalf("local login status=%d cookie=%v", w.Code, cookies)
	}
	if w := request(http.MethodGet, "/setup", nil, cookies[0]); w.Code != http.StatusOK {
		t.Fatalf("local session status=%d", w.Code)
	}
}
