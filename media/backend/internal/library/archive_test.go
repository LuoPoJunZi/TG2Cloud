package library

import (
	"bytes"
	"context"
	"crypto/sha256"
	"database/sql"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

var morning = time.Date(2026, 1, 2, 0, 30, 0, 0, time.UTC)

func must(t *testing.T, e error) {
	t.Helper()
	if e != nil {
		t.Fatal(e)
	}
}

type davFixture struct {
	sync.Mutex
	url   string
	fault string
	data  map[string][]byte
	puts  int
}

func dav(t *testing.T, l *Library) *davFixture {
	t.Helper()
	d := &davFixture{data: map[string][]byte{}}
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		d.Lock()
		defer d.Unlock()
		user, p, ok := r.BasicAuth()
		if !ok || user != "tester" || p != password {
			w.WriteHeader(401)
			return
		}
		key := r.URL.Path
		if !strings.HasPrefix(key, "/课程/") && !strings.HasPrefix(key, "/other/") {
			t.Error("outside destination")
			w.WriteHeader(400)
			return
		}
		b, exists := d.data[key]
		if strings.HasPrefix(key, "/课程/") && d.fault == "limited" && r.Method == "PUT" {
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}
		switch r.Method {
		case "PROPFIND":
			if r.Header.Get("Depth") != "0" {
				t.Error("recursive check")
			}
			w.WriteHeader(207)
			fmt.Fprint(w, `<multistatus xmlns="DAV:"><response><propstat><prop><resourcetype><collection/></resourcetype></prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>`)
		case "PUT":
			if exists || r.Header.Get("If-None-Match") != "*" {
				w.WriteHeader(412)
				return
			}
			d.puts++
			if d.fault == "denied" {
				w.WriteHeader(403)
				return
			}
			body, err := io.ReadAll(r.Body)
			if err != nil {
				t.Error(err)
				return
			}
			if d.fault == "corrupt" {
				body[len(body)/2] ^= 1
			}
			d.data[key] = body
			if d.fault == "lost" {
				w.WriteHeader(502)
				return
			}
			w.WriteHeader(201)
		case "GET", "HEAD":
			if d.fault == "redirect" {
				w.Header().Set("Location", "https://invalid.example/")
				w.WriteHeader(302)
				return
			}
			if !exists {
				w.WriteHeader(404)
				return
			}
			if d.fault == "wrong-offset" {
				w.Header().Set("Content-Range", fmt.Sprintf("bytes 0-99/%d", len(b)))
				w.WriteHeader(206)
				w.Write(b[:100])
				return
			}
			if d.fault == "no-range" {
				w.Write(b)
				return
			}
			http.ServeContent(w, r, key, time.Time{}, bytes.NewReader(b))
		default:
			t.Errorf("unexpected DAV operation: %s", r.Method)
			w.WriteHeader(405)
		}
	}))
	t.Cleanup(s.Close)
	d.url = s.URL
	for _, name := range []string{"FIRST", "SECOND"} {
		t.Setenv("TG2CLOUD_MEDIA_"+name+"_USER", "tester")
		t.Setenv("TG2CLOUD_MEDIA_"+name+"_PASSWORD", password)
	}
	must(t, l.AddDrive(t.Context(), Drive{"FIRST", "webdav", s.URL + "/课程/", false}))
	must(t, l.AddDrive(t.Context(), Drive{"SECOND", "webdav", s.URL + "/other", false}))
	return d
}
func (d *davFixture) set(f string) { d.Lock(); defer d.Unlock(); d.fault = f }
func (d *davFixture) writes() int  { d.Lock(); defer d.Unlock(); return d.puts }

func jobFor(t *testing.T, l *Library, id string) Job {
	t.Helper()
	j, err := l.job(t.Context(), id)
	must(t, err)
	return j
}
func step(t *testing.T, l *Library, now time.Time, want bool) {
	t.Helper()
	busy, err := l.Tick(t.Context(), now)
	must(t, err)
	if busy != want {
		t.Fatalf("worker busy %v expected %v", busy, want)
	}
}
func config(target, mode string, release bool) Policy {
	return Policy{Target: target, Mode: mode, At: "01:00", Release: release}
}

func TestTargetBindingAndPlayback(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	d := dav(t, l)
	must(t, l.CheckDrive(ctx, "FIRST"))
	if d.writes() != 0 {
		t.Fatal("directory test wrote a file")
	}
	src := newSample(t, "video.webm")
	original, err := os.ReadFile(src)
	must(t, err)
	must(t, l.Configure(ctx, config("FIRST", "instant", true)))
	v := importTest(t, l, src)
	must(t, l.Configure(ctx, config("SECOND", "instant", false)))
	other := importTest(t, l, newSample(t, "other.mp4"))
	step(t, l, morning, true)
	step(t, l, morning, true)
	j, k := jobFor(t, l, v.ID), jobFor(t, l, other.ID)
	if j.State != "remote" || k.State != "kept" || j.Drive.Name != "FIRST" || k.Drive.Name != "SECOND" {
		t.Fatal(j, k)
	}
	if _, err = os.Stat(filepath.Join(l.files, v.ID)); !os.IsNotExist(err) {
		t.Fatal("managed file not released")
	}
	if b, e := os.ReadFile(src); e != nil || !bytes.Equal(original, b) {
		t.Fatal("original damaged")
	}
	if d.writes() != 2 {
		t.Fatal("expected two uploads")
	}
	must(t, l.Close())
	l = openTest(t, root)
	if l.RemoveDrive(ctx, "FIRST") == nil {
		t.Fatal("detached active drive")
	}
	if importTest(t, l, src).ID != v.ID {
		t.Fatal("duplicate import")
	}
	if _, err = os.Stat(filepath.Join(l.files, v.ID)); !os.IsNotExist(err) {
		t.Fatal("reimport recreated archived file")
	}
	h := handler(t, l)
	w := get(h, "/play/"+v.ID, "bytes=300-399")
	if w.Code != 206 || !bytes.Equal(w.Body.Bytes(), original[300:400]) {
		t.Fatal("remote playback after restart", w.Code)
	}
	if get(h, "/cover/"+v.ID, "").Code != 200 {
		t.Fatal("cover lost")
	}
	for _, span := range []string{"bytes=-100", fmt.Sprintf("bytes=%d-", v.Size-100), fmt.Sprintf("bytes=%d-%d", v.Size-100, v.Size+10)} {
		w = get(h, "/play/"+v.ID, span)
		if w.Code != 206 || !bytes.Equal(w.Body.Bytes(), original[len(original)-100:]) {
			t.Fatal("invalid range", span)
		}
	}
	d.set("wrong-offset")
	if get(h, "/play/"+v.ID, "bytes=300-399").Code != 503 {
		t.Fatal("unrelated range accepted")
	}
	d.set("redirect")
	if get(h, "/play/"+v.ID, "").Code != 503 || get(h, "/play/"+other.ID, "").Code != 200 {
		t.Fatal("fallback or redirect")
	}
	status, err := l.Status(ctx)
	must(t, err)
	if status.LocalBytes != other.Size {
		t.Fatal(status)
	}
}

func TestFailedVerificationPreservesFile(t *testing.T) {
	for _, fault := range []string{"denied", "corrupt", "no-range", "lost", "redirect"} {
		t.Run(fault, func(t *testing.T) {
			root := t.TempDir()
			l := openTest(t, root)
			d := dav(t, l)
			d.set(fault)
			must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
			v := importTest(t, l, newSample(t, "a.webm"))
			if _, err := l.Tick(t.Context(), morning); err == nil {
				t.Fatal("fault accepted")
			}
			j := jobFor(t, l, v.ID)
			if j.Verified != 0 || j.Attempts != 1 || j.Due <= morning.Unix() {
				t.Fatal(j)
			}
			step(t, l, morning.Add(time.Second), false)
			must(t, verifyExisting(filepath.Join(l.files, v.ID), v.ID, v.Size))
			if fault == "lost" {
				must(t, l.Close())
				l = openTest(t, root)
				d.set("")
				step(t, l, morning.Add(2*time.Hour), true)
				if d.writes() != 1 || jobFor(t, l, v.ID).State != "remote" {
					t.Fatal("uncertain write duplicated")
				}
			}
		})
	}
}

type heldPlayback struct {
	*httptest.ResponseRecorder
	once            sync.Once
	started, finish chan struct{}
}

func (w *heldPlayback) Write(p []byte) (int, error) {
	w.once.Do(func() { close(w.started); <-w.finish })
	return w.ResponseRecorder.Write(p)
}

func TestActivePlaybackAndRestartCleanup(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	d := dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
	v := importTest(t, l, newSample(t, "a.webm"))
	w := &heldPlayback{ResponseRecorder: httptest.NewRecorder(), started: make(chan struct{}), finish: make(chan struct{})}
	req := httptest.NewRequest("GET", "/play/"+v.ID, nil)
	req.SetBasicAuth("admin", password)
	h := handler(t, l)
	done := make(chan struct{})
	go func() { defer close(done); h.ServeHTTP(w, req) }()
	select {
	case <-w.started:
	case <-time.After(5 * time.Second):
		close(w.finish)
		t.Fatal("playback never started")
	}
	finish := sync.OnceFunc(func() { close(w.finish); <-done })
	defer finish()
	step(t, l, morning, true)
	j := jobFor(t, l, v.ID)
	if j.State != "cleanup" || j.Verified == 0 {
		t.Fatal(j)
	}
	path := filepath.Join(l.files, v.ID)
	must(t, verifyExisting(path, v.ID, v.Size))
	finish()
	if int64(w.Body.Len()) != v.Size || w.Code != 200 {
		t.Fatal("interrupted local playback")
	}
	must(t, l.Close())
	l = openTest(t, root)
	d.set("no-range")
	if _, err := l.Tick(t.Context(), morning.Add(2*time.Minute)); err == nil {
		t.Fatal("did not reverify")
	}
	must(t, verifyExisting(path, v.ID, v.Size))
	d.set("")
	step(t, l, morning.Add(2*time.Hour), true)
	if d.writes() != 1 || jobFor(t, l, v.ID).State != "remote" {
		t.Fatal("unexpected upload")
	}
}

func TestDriveAndLease(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	for _, d := range []Drive{
		{"A", "webdav", "https://example.invalid/%2e%2e/path", false},
		{"A", "webdav", "https://user:pass@example.invalid/path", false},
		{"A", "webdav", "http://example.invalid/path", false},
		{"A", "webdav", "https://example.invalid/path?token=x", false},
		{"A", "115", "0", false}, {"../B", "115", "42", false},
	} {
		if l.AddDrive(ctx, d) == nil {
			t.Fatal("unsafe drive")
		}
	}
	must(t, l.AddDrive(ctx, Drive{"TEST", "115", "42", true}))
	if l.Configure(ctx, config("TEST", "instant", true)) == nil {
		t.Fatal("read only")
	}
	must(t, l.RemoveDrive(ctx, "TEST"))
	unlock, err := l.ServiceLock()
	must(t, err)
	other := openTest(t, root)
	if release, e := other.ServiceLock(); e == nil {
		release()
		t.Fatal("two services")
	}
	unlock()
	release, err := other.ServiceLock()
	must(t, err)
	release()
}

func TestDailyManualOff(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	d := dav(t, l)
	old := importTest(t, l, newSample(t, "old.mp4"))
	must(t, l.Configure(ctx, config("FIRST", "daily", false)))
	v := importTest(t, l, newSample(t, "daily.webm"))
	step(t, l, morning, false)
	step(t, l, morning.Add(time.Hour), true)
	if jobFor(t, l, v.ID).State != "kept" || d.writes() != 1 {
		t.Fatal("unexpected daily scope")
	}
	must(t, l.Queue(ctx, old.ID))
	must(t, l.Configure(ctx, Policy{Mode: "off"}))
	step(t, l, morning.Add(2*time.Hour), false)
	must(t, l.Configure(ctx, config("SECOND", "instant", false)))
	step(t, l, morning.Add(3*time.Hour), true)
	if jobFor(t, l, old.ID).Drive.Name != "FIRST" {
		t.Fatal("rewrote old binding")
	}
}
func TestSmartWatermarks(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	dav(t, l)
	p := config("FIRST", "smart", true)
	p.Budget = 1000
	must(t, l.Configure(ctx, p))
	for i := 0; i < 4; i++ {
		data := bytes.Repeat([]byte{byte(i)}, 200)
		id := fmt.Sprintf("%x", sha256.Sum256(data))
		must(t, os.WriteFile(filepath.Join(l.files, id), data, 0600))
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,200,1,1,1,'vp8','video/webm',1,NULL)", id, "sample")
		must(t, err)
		tx, err := l.db.Begin()
		must(t, err)
		must(t, schedule(ctx, tx, Video{ID: id, MIME: "video/webm"}, p, false))
		must(t, tx.Commit())
		if i < 3 {
			step(t, l, morning, false)
		}
	}
	for i := 0; i < 3; i++ {
		step(t, l, morning, true)
	}
	step(t, l, morning, false)
	s, err := l.Status(ctx)
	must(t, err)
	if s.LocalBytes != 200 || s.States["remote"] != 3 || s.States["waiting"] != 1 {
		t.Fatal(s)
	}
	step(t, l, morning.Add(time.Hour), true)
}
func TestUpgradeFromLibraryV1(t *testing.T) {
	db, err := sql.Open("sqlite", ":memory:")
	must(t, err)
	defer db.Close()
	_, err = db.Exec(schema)
	must(t, err)
	_, err = db.Exec("INSERT INTO videos VALUES(?,?,10,0,1,1,'vp8','video/webm',1,NULL)", strings.Repeat("1", 64), "kept")
	must(t, err)
	must(t, initialize(db))
	must(t, initialize(db))
	l := Library{db: db}
	s, err := l.Status(context.Background())
	must(t, err)
	if s.Policy.Mode != "off" || s.LocalBytes != 10 || len(s.States) != 0 {
		t.Fatal("implicit archiving")
	}
}
