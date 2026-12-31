package library

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"image/jpeg"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

const password = "only-a-synthetic-test"

func openTest(t *testing.T, root string) *Library {
	t.Helper()
	lib, err := Open(root)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { lib.Close() })
	return lib
}

func newSample(t *testing.T, filename string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), filename)
	args := []string{"-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24", "-t", "3", "-threads", "1"}
	if strings.HasSuffix(filename, ".mp4") {
		args = append(args, "-c:v", "mpeg4")
	} else {
		args = append(args, "-c:v", "libvpx")
	}
	if b, err := exec.Command("ffmpeg", append(args, path)...).CombinedOutput(); err != nil {
		t.Fatalf("synthetic clip: %v %s", err, b)
	}
	return path
}

func importTest(t *testing.T, l *Library, path string) Video {
	t.Helper()
	v, err := l.Import(t.Context(), path)
	if err != nil {
		t.Fatal(err)
	}
	return v
}
func handler(t *testing.T, l *Library) http.Handler {
	t.Helper()
	h, err := l.Handler(password)
	if err != nil {
		t.Fatal(err)
	}
	return h
}
func get(h http.Handler, path, span string) *httptest.ResponseRecorder {
	req := httptest.NewRequest("GET", path, nil)
	req.SetBasicAuth("admin", password)
	if span != "" {
		req.Header.Set("Range", span)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	return w
}
func TestImportRestart(t *testing.T) {
	root := filepath.Join(t.TempDir(), "测试 #?目录")
	root = strings.ReplaceAll(root, "?", "%")
	path := newSample(t, "课程 & demo.webm")
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	l := openTest(t, root)
	v := importTest(t, l, path)
	if v.Width != 320 || v.Height != 180 || v.Codec != "vp8" || v.Duration != 3000 || v.MIME != "video/webm" || !v.HasCover || v.Size != int64(len(data)) {
		t.Fatalf("metadata %+v", v)
	}
	if err = l.Close(); err != nil {
		t.Fatal(err)
	}
	l = openTest(t, root)
	other := filepath.Join(t.TempDir(), "another.webm")
	if err = os.WriteFile(other, data, 0600); err != nil {
		t.Fatal(err)
	}
	if again := importTest(t, l, other); again != v {
		t.Fatal("duplicate changed catalog")
	}
	entries, err := os.ReadDir(l.files)
	if err != nil || len(entries) != 1 {
		t.Fatal("duplicate data or temp left")
	}
	if b, err := os.ReadFile(path); err != nil || !bytes.Equal(b, data) {
		t.Fatal("input modified")
	}
	if err = os.Remove(other); err != nil {
		t.Fatal(err)
	}
	h := handler(t, l)
	if w := get(h, "/", ""); w.Code != 200 || !strings.Contains(w.Body.String(), "课程 &amp; demo.webm") {
		t.Fatal("page title escaping")
	}
	if w := get(h, "/api/videos?q=DEMO", ""); w.Code != 200 || !strings.Contains(w.Body.String(), v.ID) {
		t.Fatal("search")
	}
	if w := get(h, "/api/videos/"+v.ID, ""); w.Code != 200 || strings.Contains(w.Body.String(), root) {
		t.Fatal("details")
	}
	if w := get(h, "/watch/"+v.ID, ""); w.Code != 200 || !strings.Contains(w.Body.String(), "/play/"+v.ID) {
		t.Fatal("watch")
	}
	w := get(h, "/cover/"+v.ID, "")
	cover, err := jpeg.Decode(w.Body)
	if err != nil || w.Header().Get("Content-Type") != "image/jpeg" || cover.Bounds().Dx() > 640 {
		t.Fatalf("JPEG: %v", err)
	}
	w = get(h, "/play/"+v.ID, "bytes=100-199")
	if w.Code != 206 || w.Header().Get("Content-Range") != fmt.Sprintf("bytes 100-199/%d", v.Size) || !bytes.Equal(w.Body.Bytes(), data[100:200]) {
		t.Fatal("seek failed")
	}
	if get(h, "/play/"+v.ID, "bytes=999999999-").Code != 416 {
		t.Fatal("invalid range accepted")
	}
	if err = os.Remove(filepath.Join(l.files, v.ID)); err != nil {
		t.Fatal(err)
	}
	if get(h, "/play/"+v.ID, "").Code != 503 {
		t.Fatal("missing file")
	}
	if importTest(t, l, path).ID != v.ID || !bytes.Equal(get(h, "/play/"+v.ID, "").Body.Bytes(), data) {
		t.Fatal("restore from original")
	}
}
func TestImportConflict(t *testing.T) {
	l := openTest(t, t.TempDir())
	path := newSample(t, "demo.mp4")
	v := importTest(t, l, path)
	if v.MIME != "video/mp4" || !v.HasCover {
		t.Fatal(v)
	}
	dst := filepath.Join(l.files, v.ID)
	changed := bytes.Repeat([]byte("x"), int(v.Size))
	if err := os.WriteFile(dst, changed, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := l.Import(t.Context(), path); err == nil {
		t.Fatal("overwrote unowned file")
	}
	if b, err := os.ReadFile(dst); err != nil || !bytes.Equal(b, changed) {
		t.Fatal("conflict was overwritten")
	}
}
func TestParallelImports(t *testing.T) {
	root := t.TempDir()
	a, b := openTest(t, root), openTest(t, root)
	path := newSample(t, "lesson.webm")
	var wg sync.WaitGroup
	for _, l := range []*Library{a, b} {
		wg.Go(func() {
			if _, err := l.Import(t.Context(), path); err != nil {
				t.Error(err)
			}
		})
	}
	wg.Wait()
	if rows, err := a.List(t.Context(), "", 0); err != nil || len(rows) != 1 {
		t.Fatal(rows, err)
	}
	if items, err := os.ReadDir(b.files); err != nil || len(items) != 1 {
		t.Fatal(items, err)
	}
}
func TestRejectedInput(t *testing.T) {
	l := openTest(t, t.TempDir())
	root := t.TempDir()
	path := filepath.Join(root, "broken.mp4")
	for _, s := range []string{"", "invalid", "INTERNAL", "#EXTM3U\n#EXTINF:3,\nhttp://127.0.0.1:1/local.ts"} {
		if err := os.WriteFile(path, []byte(s), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := l.Import(t.Context(), path); err == nil {
			t.Fatal("invalid media accepted")
		}
		if b, err := os.ReadFile(path); err != nil || string(b) != s {
			t.Fatal("source changed")
		}
	}
	if _, err := l.Import(t.Context(), root); err == nil {
		t.Fatal("directory accepted")
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := l.Import(ctx, path); err == nil {
		t.Fatal("cancel ignored")
	}
	if items, err := os.ReadDir(l.files); err != nil || len(items) != 0 {
		t.Fatal("leaked stage")
	}
	if items, err := l.List(t.Context(), "", 0); err != nil || len(items) != 0 {
		t.Fatal("published invalid row")
	}
	var out limited
	if _, err := out.Write(make([]byte, (2<<20)+1)); err == nil {
		t.Fatal("limit not enforced")
	}
}
func TestPosterRetry(t *testing.T) {
	path := newSample(t, "sample.webm")
	l := openTest(t, t.TempDir())
	probe, err := exec.LookPath("ffprobe")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	tool, err := os.ReadFile(probe)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(dir, filepath.Base(probe)), tool, 0700); err != nil {
		t.Fatal(err)
	}
	original := os.Getenv("PATH")
	t.Setenv("PATH", dir)
	v := importTest(t, l, path)
	if v.HasCover || v.HasSheet || v.HasPreview || get(handler(t, l), "/cover/"+v.ID, "").Code != 404 {
		t.Fatal("placeholder expected")
	}
	t.Setenv("PATH", original)
	if next := importTest(t, l, path); !next.HasCover || !next.HasPreview || !next.HasSheet || next.ID != v.ID {
		t.Fatal("cover retry failed")
	}
}
func TestPrivateViews(t *testing.T) {
	l := openTest(t, t.TempDir())
	if _, err := l.Handler(""); err == nil {
		t.Fatal("empty password")
	}
	h := handler(t, l)
	for _, path := range []string{"/", "/api/archive", "/api/videos", "/health", "/watch/1", "/play/1", "/cover/1", "/api/videos/1", "/preview/1", "/storyboard/1"} {
		req := httptest.NewRequest("GET", path, nil)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		if w.Code != 401 || w.Header().Get("WWW-Authenticate") == "" {
			t.Fatal(path)
		}
		req.SetBasicAuth("admin", password)
		req.Header.Set("User-Agent", "Mozilla/5.0 Claude-Agent/1.0")
		w = httptest.NewRecorder()
		h.ServeHTTP(w, req)
		if w.Code != 403 || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
			t.Fatal("client policy")
		}
	}
	for _, path := range []string{"/play/invalid", "/play/%2e%2e%2fmedia.db", "/cover/missing", "/media.db", "/api/videos/1"} {
		if get(h, path, "").Code != 404 {
			t.Fatal("unknown ID accepted", path)
		}
	}
	if get(h, "/api/videos?page=-1", "").Code != 400 || get(h, "/health", "").Code != 200 {
		t.Fatal("bad page or health check")
	}
}
func TestPaging(t *testing.T) {
	l := openTest(t, t.TempDir())
	for i := 0; i < 25; i++ {
		if _, err := l.db.Exec("INSERT INTO videos VALUES(?,?,1,1,1,1,'vp8','video/webm',1,NULL)", fmt.Sprintf("%064x", i), fmt.Sprintf("数学 %d", i)); err != nil {
			t.Fatal(err)
		}
	}
	h := handler(t, l)
	for page, count := range map[int]int{1: 24, 2: 1, 3: 0} {
		var result listing
		if err := json.Unmarshal(get(h, fmt.Sprintf("/api/videos?page=%d", page), "").Body.Bytes(), &result); err != nil || len(result.Items) != count || (result.Next != 0) != (page == 1) {
			t.Fatal("pagination", page, err)
		}
	}
	if rows, err := l.List(t.Context(), "%", 0); err != nil || len(rows) != 0 {
		t.Fatal("wildcard should be literal")
	}
}
func TestForeignDatabase(t *testing.T) {
	db, err := sql.Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err = db.Exec("CREATE TABLE tasks(id INTEGER)"); err != nil {
		t.Fatal(err)
	}
	if initialize(db) == nil {
		t.Fatal("accepted existing database")
	}
	if _, err = db.Exec("SELECT * FROM tasks"); err != nil {
		t.Fatal("foreign table lost")
	}
}

func TestInterruptedPublish(t *testing.T) {
	root := t.TempDir()
	path := newSample(t, "interrupted.webm")
	lib := openTest(t, root)
	if _, err := lib.db.Exec("CREATE TRIGGER fail_insert BEFORE INSERT ON videos BEGIN SELECT RAISE(ABORT,'synthetic failure'); END"); err != nil {
		t.Fatal(err)
	}
	if _, err := lib.Import(t.Context(), path); err == nil {
		t.Fatal("failed transaction reported as success")
	}
	items, err := os.ReadDir(lib.files)
	if err != nil || len(items) != 1 || !validID.MatchString(items[0].Name()) {
		t.Fatal("expected one recoverable file", items, err)
	}
	id := items[0].Name()
	if get(handler(t, lib), "/play/"+id, "").Code != 404 {
		t.Fatal("uncommitted media became visible")
	}
	if _, err := lib.db.Exec("DROP TRIGGER fail_insert"); err != nil {
		t.Fatal(err)
	}
	if err := lib.Close(); err != nil {
		t.Fatal(err)
	}
	next := openTest(t, root)
	if v := importTest(t, next, path); v.ID != id || !v.HasCover {
		t.Fatal("failed to recover published file")
	}
	if entries, err := os.ReadDir(next.files); err != nil || len(entries) != 1 {
		t.Fatal("unexpected file count after recovery")
	}
}

func TestPlayHEADAndChangedLength(t *testing.T) {
	lib := openTest(t, t.TempDir())
	v := importTest(t, lib, newSample(t, "headers.webm"))
	h := handler(t, lib)
	path := "/play/" + v.ID
	req := httptest.NewRequest("HEAD", path, nil)
	req.SetBasicAuth("admin", password)
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	if w.Code != 200 || w.Body.Len() != 0 || w.Header().Get("Content-Length") != fmt.Sprint(v.Size) || w.Header().Get("Accept-Ranges") != "bytes" {
		t.Fatal("invalid HEAD response")
	}
	if err := os.Truncate(filepath.Join(lib.files, v.ID), 12); err != nil {
		t.Fatal(err)
	}
	if get(h, path, "").Code != 503 {
		t.Fatal("truncated video served")
	}
}
