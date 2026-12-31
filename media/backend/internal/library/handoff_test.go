package library

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBotReceiptAndArchive(t *testing.T) {
	root := t.TempDir()
	lib := openTest(t, root)
	ctx := t.Context()
	// Reopen an existing phase-three database with its policy intact.
	d := dav(t, lib)
	must(t, lib.Configure(ctx, config("FIRST", "instant", true)))
	_, err := lib.db.Exec("DROP TABLE members; DROP VIEW catalog; DROP TABLE labels; DROP TABLE handoffs; PRAGMA user_version=2")
	must(t, err)
	must(t, lib.Close())
	lib = openTest(t, root)
	path := newSample(t, "7-clip.mp4")
	data, err := os.ReadFile(path)
	must(t, err)
	h := handoff{Key: strings.Repeat("a", 64), ID: fmt.Sprintf("%x", sha256.Sum256(data)), Size: int64(len(data)), File: filepath.Base(path), Title: "clip.mp4", Source: "测试频道", Folder: "分类/课程"}
	key := strings.Repeat("test", 10)
	site, err := lib.Handler(password)
	must(t, err)
	private, err := lib.WithBot(site, filepath.Dir(path), key)
	must(t, err)
	post := func(handler http.Handler, token string, want int) {
		t.Helper()
		b, _ := json.Marshal(h)
		w := httptest.NewRecorder()
		r := httptest.NewRequest("POST", "/internal/ingest", bytes.NewReader(b))
		nonce := strings.Repeat("c", 64)
		r.Header.Set("X-Media-Nonce", nonce)
		r.Header.Set("X-Media-Signature", sign(token, "request", nonce, r.URL.Path, b))
		handler.ServeHTTP(w, r)
		if want == 200 && w.Header().Get("X-Media-Signature") != sign(token, "response", nonce, r.URL.Path, w.Body.Bytes()) {
			t.Fatal("invalid receipt signature")
		}
		if w.Code != want {
			t.Fatalf("status %d want %d", w.Code, want)
		}
	}
	post(private, password, 403)
	post(site, key, 401)
	good := h
	h.File = "../7-clip.mp4"
	post(private, key, 400)
	h.File = "7.part"
	post(private, key, 400)
	h.File = "7-other-clip.mp4"
	post(private, key, 400)
	h = good
	h.Size++
	post(private, key, 409)
	h = good
	post(private, key, 200)
	post(private, key, 200)
	for _, query := range []string{"测试频道", "课程", "clip"} {
		videos, e := lib.List(ctx, query, 0)
		must(t, e)
		if len(videos) != 1 || videos[0].ID != h.ID {
			t.Fatal("metadata search failed")
		}
	}
	h.ID = strings.Repeat("b", 64)
	post(private, key, 409)
	h = good
	step(t, lib, morning, true)
	if jobFor(t, lib, h.ID).State != "remote" {
		t.Fatal("no archive")
	}
	post(private, key, 200)
	h.Key = strings.Repeat("2", 64)
	post(private, key, 200)
	if d.writes() != 1 {
		t.Fatal("duplicate archive")
	}
	if _, e := os.Stat(filepath.Join(lib.files, h.ID)); !os.IsNotExist(e) {
		t.Fatal("local file recreated")
	}
	if b, e := os.ReadFile(path); e != nil || !bytes.Equal(b, data) {
		t.Fatal("inbox changed")
	}
	d.Lock()
	clear(d.data)
	d.Unlock()
	post(private, key, 503)
}
