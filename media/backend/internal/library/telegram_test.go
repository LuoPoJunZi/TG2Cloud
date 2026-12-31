package library

import (
	"bytes"
	"encoding/json"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

func sampleBot() botSnapshot {
	return botSnapshot{Epoch: strings.Repeat("a", 32), Time: time.Now().Unix(), Logged: true, Enabled: true, Connected: true, Queued: 4, Active: 2, Pending: 1, Sources: []telegramSource{
		{ID: 1, Revision: 2, Title: "城市漫步 · 旅行影像", Enabled: true, Auto: true, Groups: 1, Minimum: 50 << 20, Excluded: []string{"广告", "内部群", "搜索引擎"}},
		{ID: 2, Revision: 3, Title: "自然摄影交流群", Gap: true, Minimum: 0, Groups: 2},
	}}
}

func TestBotPanelExchange(t *testing.T) {
	l := openTest(t, t.TempDir())
	key := strings.Repeat("demo", 10)
	private, err := l.WithBot(handler(t, l), t.TempDir(), key)
	must(t, err)
	l.SetMediaHTTPS("media.example")
	const path = "/internal/telegram"
	s := sampleBot()
	sync := func(token, secret string, code int) botReply {
		data, e := json.Marshal(s)
		must(t, e)
		nonce := strings.Repeat(token, 64)
		req := httptest.NewRequest("POST", path, bytes.NewReader(data))
		req.Header.Set("X-Media-Nonce", nonce)
		req.Header.Set("X-Media-Signature", sign(secret, "request", nonce, path, data))
		w := httptest.NewRecorder()
		private.ServeHTTP(w, req)
		if w.Code != code {
			t.Fatalf("status %d", w.Code)
		}
		var reply botReply
		if code == 200 {
			if w.Header().Get("X-Media-Signature") != sign(key, "response", nonce, path, w.Body.Bytes()) {
				t.Fatal("unsigned")
			}
			must(t, json.Unmarshal(w.Body.Bytes(), &reply))
		}
		return reply
	}
	sync("b", "wrong", 403)
	if sync("b", key, 200).Origin != "https://media.example" {
		t.Fatal("missing origin")
	}
	sync("b", key, 400)
	values := "epoch=" + s.Epoch + "&id=2&revision=3&action=auto"
	requestAs(t, l, taskAdmin, "/telegram", values, 409)
	values += "&confirm=yes"
	requestAs(t, l, taskAdmin, "/telegram", values, 303)
	s.Time--
	sync("9", key, 400)
	s.Time++
	requestAs(t, l, taskAdmin, "/telegram", values, 409)
	cmd := sync("c", key, 200).Command
	if cmd == nil || cmd.Action != "auto" || cmd.ID != 2 || cmd.Revision != 3 {
		t.Fatal("not delivered")
	}
	if sync("d", key, 200).Command != nil {
		t.Fatal("redelivered")
	}
	s.Result = &botResult{Key: cmd.Key, Status: "ok"}
	s.Sources[1].Revision++
	s.Sources[1].Auto = true
	sync("e", key, 200)
	if !strings.Contains(requestAs(t, l, taskAdmin, "/telegram", "", 200), "Bot 已执行") {
		t.Fatal("receipt lost")
	}
	requestAs(t, l, taskAdmin, "/telegram", values, 409)
	requestAs(t, l, taskAdmin, "/telegram", "epoch="+s.Epoch+"&action=add&reference=private", 303)
	l.panel.deadline = time.Now().Add(-time.Minute)
	if sync("f", key, 200).Command != nil {
		t.Fatal("stale command")
	}
	s.Time -= 100
	sync("0", key, 400)
	l.panel.latest.Time = s.Time
	requestAs(t, l, taskAdmin, "/telegram", "epoch="+s.Epoch+"&action=stop&confirm=yes", 409)
	w := httptest.NewRecorder()
	r := httptest.NewRequest("POST", "/telegram", nil)
	r.SetBasicAuth("admin", password)
	r.Header.Set("Sec-Fetch-Site", "cross-site")
	private.ServeHTTP(w, r)
	if w.Code != 403 {
		t.Fatal("cross-origin")
	}
}

func TestTelegramLinkAfterLogin(t *testing.T) {
	l := openTest(t, t.TempDir())
	site, err := l.PublicHandler("media.example", password)
	must(t, err)
	for _, dest := range []string{"/telegram", "/tasks", "/watch/" + strings.Repeat("e", 64), "//outside.example", "/watch/../admin", "https://outside.example"} {
		want := "/"
		if dest == "/tasks" || dest == "/telegram" || dest == "/watch/"+strings.Repeat("e", 64) {
			want = dest
			w := httptest.NewRecorder()
			site.ServeHTTP(w, httptest.NewRequest("GET", "https://media.example"+dest, nil))
			u, err := url.Parse(w.Header().Get("Location"))
			must(t, err)
			if u.Path != "/login" || u.Query().Get("next") != dest {
				t.Fatal("lost private link")
			}
		}
		f := url.Values{"name": {"admin"}, "password": {password}, "next": {dest}}
		r := httptest.NewRequest("POST", "https://media.example/login", strings.NewReader(f.Encode()))
		r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		r.Header.Set("Sec-Fetch-Site", "same-origin")
		w := httptest.NewRecorder()
		site.ServeHTTP(w, r)
		if w.Code != 303 || w.Header().Get("Location") != want {
			t.Fatal(w.Code, w.Header().Get("Location"))
		}
	}
}
