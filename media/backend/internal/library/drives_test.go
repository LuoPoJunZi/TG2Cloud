package library

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

type mockCloud struct {
	t         *testing.T
	challenge string
	refresh   atomic.Int32
	code      int
	reject    bool
}

func (m *mockCloud) RoundTrip(r *http.Request) (*http.Response, error) {
	body := ""
	switch r.URL.Path {
	case "/open/authDeviceCode":
		m.challenge = r.FormValue("code_challenge")
		if r.FormValue("client_id") != "123" || r.FormValue("code_challenge_method") != "sha256" {
			m.t.Error("bad challenge")
		}
		body = `{"state":1,"data":{"uid":"uid","sign":"sign","time":12,"qrcode":"offline-QR"}}`
	case "/get/status/":
		if r.URL.Query().Get("uid") != "uid" {
			m.t.Error("missing uid")
		}
		body = `{"state":1,"data":{"status":2}}`
	case "/open/deviceCodeToToken":
		hash := sha256.Sum256([]byte(r.FormValue("code_verifier")))
		if m.challenge != base64.RawURLEncoding.EncodeToString(hash[:]) {
			m.t.Error("bad verifier")
		}
		body = `{"state":1,"data":{"access_token":"private-access","refresh_token":"private-refresh","expires_in":7200}}`
	case "/open/user/info":
		if r.Method != "GET" || r.Header.Get("Authorization") != "Bearer private-access" {
			m.t.Error("wrong identity request")
		}
		body = `{"state":true,"data":{"user_id":"1234567890123456789"}}`
	case "/open/ufile/files":
		if m.reject && r.Header.Get("Authorization") != "Bearer rotated-access" {
			body = `{"state":false,"code":40140125}`
			break
		}
		if r.URL.Query().Get("cid") == "99" {
			body = `{"state":true,"count":0,"data":[]}`
			break
		}
		body = `{"state":true,"count":2,"data":[{"fc":"0","fid":"99","pid":"0","fn":"测试目录"},{"fc":"1","fid":"98","pid":"0","fn":"not-a-folder"}]}`
	case "/open/refreshToken":
		m.refresh.Add(1)
		if r.FormValue("refresh_token") != "private-refresh" {
			m.t.Error("unexpected refresh")
		}
		body = `{"state":1,"data":{"access_token":"rotated-access","refresh_token":"rotated-refresh","expires_in":7200}}`
		if m.code != 0 {
			body = fmt.Sprintf(`{"state":0,"code":%d}`, m.code)
		}
	case "/videos/":
		if r.Method != "PROPFIND" || r.Header.Get("Depth") != "0" {
			m.t.Error("unexpected DAV operation")
		}
		return &http.Response{StatusCode: 207, Body: io.NopCloser(strings.NewReader("<multistatus><response><propstat><status>HTTP/1.1 200 OK</status><prop><resourcetype><collection/></resourcetype></prop></propstat></response></multistatus>"))}, nil
	default:
		return nil, fmt.Errorf("unexpected request")
	}
	return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
}
func drivePost(t *testing.T, h http.Handler, form, want string) string {
	t.Helper()
	r := httptest.NewRequest("POST", "/drives", strings.NewReader(form))
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	r.SetBasicAuth("admin", password)
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	s := w.Body.String()
	if w.Code != 200 || !strings.Contains(s, want) || strings.Contains(s, "private-") || strings.Contains(s, "not-a-folder") {
		t.Fatalf("expected %q status=%d", want, w.Code)
	}
	return s
}
func TestDrivePortal(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	m := &mockCloud{t: t}
	l.transport = m
	h := handler(t, l)
	s := drivePost(t, h, "action=start&app=123", "检查授权")
	match := regexp.MustCompile("/drives/qr/([a-f0-9]+)").FindStringSubmatch(s)
	if len(match) != 2 || get(h, match[0], "").Header().Get("Content-Type") != "image/png" {
		t.Fatal("missing QR")
	}
	drivePost(t, h, "action=poll&session="+match[1], "测试目录")
	if get(h, match[0], "").Code != 404 {
		t.Fatal("replay")
	}
	const selectDir = "action=select&parent=0&offset=0&account=115:1234567890123456789&name=cloud&folder="
	drivePost(t, h, selectDir+"98", "目录已变更")
	drivePost(t, h, selectDir+"99", "目录已添加")
	drivePost(t, h, "action=browse&account=115:1234567890123456789&parent=99&offset=0", "本页没有子目录")
	drivePost(t, h, "action=policy&target=CLOUD&mode=instant&at=01:00&budget=0", "设置已保存")
	drivePost(t, h, "action=remove&name=CLOUD&confirm=on", "不能移除")
	drivePost(t, h, "action=forget&account=115:1234567890123456789&confirm=on", "请先确认")
	drivePost(t, h, "action=dav&name=dav&user=user&password=private-dav&readonly=on&folder="+url.QueryEscape("https://example.org/videos"), "WebDAV 已保存")
	drivePost(t, h, "action=policy&target=DAV&mode=instant&at=01:00&budget=0", "可写目标")
	drivePost(t, h, "action=check&name=DAV", "目录读取成功")
	m.reject = true
	l.Close()
	b, e := os.ReadFile(filepath.Join(root, "tg2cloud-media-v1", "media.db"))
	if e != nil || strings.Contains(string(b), "private-") {
		t.Fatal("plain credentials")
	}
	l = openTest(t, root)
	l.transport = m
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Go(func() {
			if l.CheckDrive(t.Context(), "CLOUD") != nil {
				t.Error("authenticated listing failed")
			}
		})
	}
	wg.Wait()
	if m.refresh.Load() != 1 {
		t.Fatal("duplicate rotation")
	}
	l.Close()
	l = openTest(t, root)
	if c, e := l.credentials(t.Context(), "CLOUD"); e != nil || c.Refresh != "rotated-refresh" {
		t.Fatal("lost rotated credentials")
	}
	if e = os.Remove(filepath.Join(root, "tg2cloud-media-v1", "drives.key")); e != nil {
		t.Fatal(e)
	}
	if _, e = l.credentials(t.Context(), "CLOUD"); e == nil {
		t.Fatal("missing key accepted")
	}
}

func TestAutomaticDriveAlias(t *testing.T) {
	for _, tc := range []struct{ folder, want string }{{"103557254", "TG_103557254"}, {"", "TG_FOLDER"}, {"folder-name", "TG_FOLDER"}} {
		got := automaticDriveAlias(tc.folder)
		if got != tc.want {
			t.Fatalf("automaticDriveAlias(%q)=%q, want %q", tc.folder, got, tc.want)
		}
		if err := (Drive{Name: got, Kind: "115", Folder: tc.folder}).validate(); cid.MatchString(tc.folder) && err != nil {
			t.Fatalf("generated alias %q rejected: %v", got, err)
		}
	}
}
func TestRenewalStops(t *testing.T) {
	for _, code := range []int{40140116, 40140119, 40140120, 40140137, 500} {
		l := openTest(t, t.TempDir())
		m := &mockCloud{t: t, code: code}
		l.transport = m
		ctx := context.Background()
		if e := l.bind(ctx, Drive{}, "115:2", "", credential{Access: "private-access", Refresh: "private-refresh"}, time.Now().Unix()+100); e != nil {
			t.Fatal(e)
		}
		l.renewDue(ctx)
		l.renewDue(ctx)
		var retry int64
		if e := l.db.QueryRow("SELECT retry FROM vault").Scan(&retry); e != nil || m.refresh.Load() != 1 || (retry < 0) != (code != 500) {
			t.Fatal("retry policy", code)
		}
	}
}
func TestDriveAuthorization(t *testing.T) {
	l := openTest(t, t.TempDir())
	for _, role := range []string{"viewer", "editor", "admin"} {
		r := asUser(httptest.NewRequest("POST", "/drives", nil), identity{Name: "x", Role: role})
		w := httptest.NewRecorder()
		l.routes().ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatal("accepted cross-site POST")
		}
		if role != "admin" {
			w = httptest.NewRecorder()
			l.routes().ServeHTTP(w, asUser(httptest.NewRequest("GET", "/drives", nil), identity{Name: "x", Role: role}))
			if w.Code != 403 {
				t.Fatal("unauthorized")
			}
		}
	}
}
func TestVaultMigrationAndRefresh(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	must(t, l.AddDrive(ctx, Drive{"OLD", "115", "42", false}))
	_, e := l.db.Exec("DROP TRIGGER unbind; DROP TABLE bindings; DROP TABLE vault; PRAGMA user_version=5")
	must(t, e)
	l.Close()
	l = openTest(t, root)
	t.Setenv("TG2CLOUD_MEDIA_OLD_TOKEN", "legacy")
	if _, e := l.connect(ctx, Drive{"OLD", "115", "42", false}); e != nil {
		t.Fatal(e)
	}
	m := &mockCloud{t: t}
	l.transport = m
	for _, id := range []string{"115:1", "115:2"} {
		must(t, l.bind(ctx, Drive{}, id, "", credential{Access: "private-access", Refresh: "private-refresh"}, time.Now().Unix()+100))
	}
	l.renewDue(ctx)
	l.renewDue(ctx)
	if m.refresh.Load() != 2 {
		t.Fatal("accounts not renewed independently")
	}
	h := handler(t, l)
	drivePost(t, h, "action=policy&target=OLD&mode=smart&release=on&budget=1.5&at=01:00", "设置已保存")
	s, e := l.Status(ctx)
	must(t, e)
	if s.Policy.Budget != 3<<29 {
		t.Fatal("budget unit")
	}
	drivePost(t, h, "action=forget&account=115:2&confirm=on", "已移除本机授权")
	if _, err := l.unlock(ctx, "115:2"); err == nil {
		t.Fatal("removed account accessible")
	}
}
