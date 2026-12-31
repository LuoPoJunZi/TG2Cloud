package library

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"testing"
)

func setupPost(t *testing.T, h http.Handler, form string) *httptest.ResponseRecorder {
	t.Helper()
	r := httptest.NewRequest("POST", "/setup", strings.NewReader(form))
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	r.SetBasicAuth("admin", password)
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	return w
}

func TestWebSetupOnboarding(t *testing.T) {
	t.Setenv("TG2CLOUD_MEDIA_PASSWORD", "")
	l := openTest(t, t.TempDir())
	h := handler(t, l)
	if w := get(h, "/setup", ""); w.Code != 200 || !strings.Contains(w.Body.String(), "首次设置向导") {
		t.Fatalf("setup page status=%d", w.Code)
	}
	if w := setupPost(t, h, "action=admin&password=synthetic-web-admin-password&confirm=synthetic-web-admin-password"); w.Code != 303 {
		t.Fatalf("admin setup status=%d", w.Code)
	}
	if w := setupPost(t, h, "action=bot&api_id=123&api_hash=hash123&bot_token=123:token_value&admin_id=456"); w.Code != 303 {
		t.Fatalf("bot setup status=%d", w.Code)
	}
	config, err := os.ReadFile(l.botConfigPath())
	if err != nil || !strings.Contains(string(config), "123:token_value") {
		t.Fatal("bot config was not saved")
	}
	if w := setupPost(t, h, "action=listener_start&phone=%2B8613812345678"); w.Code != 303 {
		t.Fatalf("listener start status=%d", w.Code)
	}
	if got := l.listenerState(); got != "requested" {
		t.Fatalf("listener state=%q", got)
	}
	if w := setupPost(t, h, "action=listener_code&code=123456"); w.Code != 303 {
		t.Fatalf("listener code status=%d", w.Code)
	}
	if got := l.listenerState(); got != "code_required" {
		t.Fatalf("listener code state=%q", got)
	}
	if w := setupPost(t, h, "action=complete"); w.Code != 303 {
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
	getSetup := func(auth string) *httptest.ResponseRecorder {
		r := httptest.NewRequest("GET", "/setup", nil)
		if auth != "" {
			r.SetBasicAuth("admin", auth)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	if w := getSetup(""); w.Code != 200 || !strings.Contains(w.Body.String(), "管理员密码") {
		t.Fatalf("initial setup status=%d", w.Code)
	}
	password := "synthetic-web-admin-password"
	r := httptest.NewRequest("POST", "/setup", strings.NewReader("action=admin&password="+url.QueryEscape(password)+"&confirm="+url.QueryEscape(password)))
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != http.StatusSeeOther {
		t.Fatalf("save admin status=%d", w.Code)
	}
	if w := getSetup(""); w.Code != http.StatusUnauthorized {
		t.Fatalf("unauthed setup status=%d", w.Code)
	}
	if w := getSetup(password); w.Code != http.StatusOK {
		t.Fatalf("saved admin status=%d", w.Code)
	}
	updated := "synthetic-updated-admin-password"
	r = httptest.NewRequest("POST", "/setup", strings.NewReader("action=admin&password="+url.QueryEscape(updated)+"&confirm="+url.QueryEscape(updated)))
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	r.SetBasicAuth("admin", password)
	w = httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != http.StatusSeeOther || getSetup(password).Code != http.StatusUnauthorized || getSetup(updated).Code != http.StatusOK {
		t.Fatalf("admin password update failed: status=%d old=%d new=%d", w.Code, getSetup(password).Code, getSetup(updated).Code)
	}
	if _, _, configured, err := l.adminCredential(t.Context()); err != nil || !configured {
		t.Fatalf("credential configured=%v err=%v", configured, err)
	}
}
