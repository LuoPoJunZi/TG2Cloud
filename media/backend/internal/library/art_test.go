package library

import (
	"bytes"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
	"time"
)

func artUsage(t *testing.T, l *Library) int64 {
	t.Helper()
	var n int64
	must(t, l.db.QueryRow("SELECT used FROM art_budget").Scan(&n))
	return n
}
func TestArtworkUpgradeFromTen(t *testing.T) {
	ctx := t.Context()
	root := t.TempDir()
	l := openTest(t, root)
	path := newSample(t, "original.webm")
	local := importTest(t, l, path)
	data, err := os.ReadFile(path)
	must(t, err)
	f := mountFixture(t, l, "NAS", data)
	id := mountedID(t, l, f.Name)
	// Recreate the previous schema without touching the existing index.
	_, err = l.db.Exec("DROP TRIGGER forget_art; DROP TABLE art_enabled; DROP TABLE art_jobs; DROP TABLE art_budget; PRAGMA user_version=10")
	must(t, err)
	must(t, l.Close())
	l = openTest(t, root)
	if busy, e := l.artNext(ctx); busy || e != nil || f.reads.Load() != 0 || id != mountedID(t, l, f.Name) {
		t.Fatal("upgrade changed the existing mount or started a download")
	}
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	if busy, e := l.artNext(ctx); !busy || e != nil {
		t.Fatalf("generation after upgrade: %v", e)
	}
	mountForm(t, l, f.Drive, "off", 2, 303)
	h := handler(t, l)
	for _, prefix := range []string{"/cover/", "/preview/", "/storyboard/", "/play/"} {
		if get(h, prefix+id, "").Code != 404 || get(h, prefix+local.ID, "").Code != 200 {
			t.Fatalf("local and mounted assets not isolated for %s", prefix)
		}
	}
}

func TestMountedArtwork(t *testing.T) {
	ctx := t.Context()
	root := t.TempDir()
	l := openTest(t, root)
	data, err := os.ReadFile(newSample(t, "media.webm"))
	must(t, err)
	f := mountFixture(t, l, "NAS", data)
	id := mountedID(t, l, f.Name)
	if busy, e := l.artNext(ctx); busy || e != nil || f.reads.Load() != 0 {
		t.Fatal("existing mounts must opt in")
	}
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	if busy, e := l.artNext(ctx); !busy || e != nil {
		t.Fatalf("generation %v", e)
	}
	v, err := l.Get(ctx, id)
	must(t, err)
	if !v.HasPreview || !v.HasSheet || !v.HasCover || v.Width != 320 || v.Height != 180 || v.Duration != 3000 || v.FPS != 24 || v.Codec != "vp8" || v.MIME != "video/webm" {
		t.Fatalf("incomplete generated metadata %+v", v)
	}
	if f.reads.Load() != 1 || artUsage(t, l) != int64(len(data)) {
		t.Fatal("decoder requests not shared")
	}
	files, err := os.ReadDir(l.files)
	must(t, err)
	if len(files) > 0 {
		t.Fatal("remote original stored locally")
	}
	check := func(code int) {
		h := handler(t, l)
		for _, prefix := range []string{"/cover/", "/storyboard/", "/preview/"} {
			w := get(h, prefix+id, "")
			if w.Code != code || code == 200 && w.Body.Len() < 100 {
				t.Fatalf("%s %d", prefix, w.Code)
			}
		}
	}
	check(200)
	mountForm(t, l, f.Drive, "refresh", 2, 303)
	scanOnce(t, l, true)
	must(t, l.Close())
	l = openTest(t, root)
	if busy, e := l.artNext(ctx); busy || e != nil || f.reads.Load() != 1 {
		t.Fatal("regenerated after restart")
	}
	check(200)
	f.fault.Store(1)
	mountForm(t, l, f.Drive, "refresh", 3, 303)
	scanOnce(t, l, false)
	check(200)
	f.fault.Store(2)
	mountForm(t, l, f.Drive, "refresh", 4, 303)
	scanOnce(t, l, true)
	check(404)
	var count int
	must(t, l.db.QueryRow("SELECT count(*) FROM art_jobs").Scan(&count))
	if count != 0 {
		t.Fatal("removed file retained cached assets")
	}
}
func readerFixture(t *testing.T, l *Library, f *scanDAV) *artReader {
	ctx := t.Context()
	id := mountedID(t, l, f.Name)
	v, e := l.Get(ctx, id)
	must(t, e)
	j, tag, e := l.mountedJob(ctx, v)
	must(t, e)
	r, e := l.connect(ctx, j.Drive)
	must(t, e)
	r.etag = tag
	a := &artReader{ctx: ctx, l: l, job: j, source: r, blocks: map[int64][]byte{}}
	must(t, l.db.QueryRow("SELECT token FROM art_enabled").Scan(&a.token))
	return a
}
func TestArtworkRangeAndQuotas(t *testing.T) {
	l := openTest(t, t.TempDir())
	data := make([]byte, artItem+artBlock)
	data[len(data)-1] = 123
	f := mountFixture(t, l, "NAS", data)
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	a := readerFixture(t, l, f)
	var b [1]byte
	_, e := a.ReadAt(b[:], int64(len(data)-1))
	must(t, e)
	if b[0] != 123 || artUsage(t, l) != artBlock {
		t.Fatal("tail seek fetched original")
	}
	a.used = artItem
	if _, e = a.ReadAt(b[:], 0); !errors.Is(e, errLimit) {
		t.Fatal("per-video cap")
	}
	_, e = l.db.Exec("UPDATE art_budget SET used=?", artDaily)
	must(t, e)
	if busy, e := l.artNext(t.Context()); busy || e != nil {
		t.Fatal("daily cap")
	}
	if _, e = readerFixture(t, l, f).ReadAt(b[:], 0); !errors.Is(e, errLimit) || f.reads.Load() != 1 {
		t.Fatal("daily quota exceeded")
	}
	_, e = l.db.Exec("UPDATE art_budget SET day=day-1")
	must(t, e)
	_, e = readerFixture(t, l, f).ReadAt(b[:], 0)
	must(t, e)
	if artUsage(t, l) != artBlock {
		t.Fatal("daily reset")
	}
	token := a.token
	id := a.job.Video
	out := artwork{Video: Video{ID: id, Width: 10, Height: 10}, cover: []byte("fixture")}
	must(t, l.saveArt(t.Context(), id, token, out))
	_, e = l.db.Exec("UPDATE art_jobs SET bytes=?", artCache)
	must(t, e)
	g := mountFixture(t, l, "DISK", []byte("fixture"))
	mountForm(t, l, g.Drive, "enable-art", 1, 303)
	if busy, e := l.artNext(t.Context()); busy || e != nil || g.reads.Load() > 0 {
		t.Fatal("cache quota exceeded")
	}
	mountForm(t, l, f.Drive, "clear-art", 2, 303)
	if get(handler(t, l), "/cover/"+id, "").Code != 404 {
		t.Fatal("cached cover still accessible")
	}
	mountForm(t, l, f.Drive, "enable-art", 3, 303)
	if !errors.Is(l.saveArt(t.Context(), id, token, out), errScope) {
		t.Fatal("accepted stale job")
	}
	mountForm(t, l, f.Drive, "off", 4, 303)
	a.used = 0
	a.failed = nil
	if _, e = a.readBlock(artBlock); e == nil {
		t.Fatal("read after unmount")
	}
}

type art115 struct {
	*list115
	links int
}

func (s *art115) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Host == "mock.115.com" {
		if r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
			s.t.Fatal("credentials sent to CDN")
		}
		w := httptest.NewRecorder()
		http.ServeContent(w, r, "clip.mp4", time.Time{}, bytes.NewReader(s.data))
		resp := w.Result()
		resp.Request = r
		return resp, nil
	}
	if r.URL.Path == "/open/ufile/downurl" {
		s.links++
	}
	if r.URL.Path == "/open/ufile/files" && r.URL.Query().Get("cid") == "42" {
		w := httptest.NewRecorder()
		fmt.Fprintf(w, `{"state":true,"code":0,"count":1,"data":[{"fid":"123","pid":"42","fn":"clip.mp4","fc":"1","fs":%d,"pc":"example","sha1":"0123456789012345678901234567890123456789"}]}`, len(s.data))
		return w.Result(), nil
	}
	return s.list115.RoundTrip(r)
}
func TestArtwork115ReusesValidatedRequest(t *testing.T) {
	l := openTest(t, t.TempDir())
	s := &art115{list115: &list115{test115: &test115{t: t, data: make([]byte, artBlock*2)}}}
	l.transport = s
	t.Setenv("TG2CLOUD_MEDIA_CLOUD_TOKEN", "fixture")
	d := Drive{"CLOUD", "115", "241", true}
	must(t, l.AddDrive(t.Context(), d))
	mountForm(t, l, d, "mount", 0, 303)
	scanOnce(t, l, true)
	mountForm(t, l, d, "enable-art", 1, 303)
	a := readerFixture(t, l, &scanDAV{Drive: d})
	for _, start := range []int64{0, artBlock} {
		_, err := a.readBlock(start)
		must(t, err)
	}
	if s.links != 1 || s.writes != 0 {
		t.Fatal("repeated directory/link calls or write")
	}
}

func TestArtworkRefusesIgnoredRangesAndStaleETag(t *testing.T) {
	l := openTest(t, t.TempDir())
	f := mountFixture(t, l, "NAS", []byte("bad media"))
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	for _, mode := range []int32{3, 4} {
		f.fault.Store(mode)
		a := readerFixture(t, l, f)
		if _, e := a.readBlock(0); !errors.Is(e, errConflict) {
			t.Fatal("unexpected response accepted")
		}
	}
	if busy, e := l.artNext(t.Context()); !busy || e == nil {
		t.Fatal("invalid file accepted")
	}
	if busy, e := l.artNext(t.Context()); busy || e != nil {
		t.Fatal("hot retry")
	}
	f.fault.Store(0)
	if get(handler(t, l), "/play/"+mountedID(t, l, f.Name), "bytes=0-1").Code != 206 {
		t.Fatal("art failure blocked playback")
	}
}
