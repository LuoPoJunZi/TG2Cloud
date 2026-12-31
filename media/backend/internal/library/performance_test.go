package library

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
)

// Synthetic byte ranges span the 32-bit offset boundary without allocating
// a multi-GiB fixture. Each MiB starts with its own block index.
type patternedFile struct{}

func (patternedFile) ReadAt(p []byte, off int64) (int, error) {
	clear(p)
	for i := (-off) & (mib - 1); i < int64(len(p)); i += mib {
		p[i] = byte(((off+i)/mib)%251 + 1)
	}
	return len(p), nil
}

type largeWeb struct {
	memoryWeb
	resumed  atomic.Bool
	requests atomic.Int32
}

func (w *largeWeb) Read(_ context.Context, _, id string, size int64, _, span, _ string) (*http.Response, string, error) {
	w.requests.Add(1)
	start, end, ok := byteRange(span, size)
	if !ok || id != "112" {
		return nil, "", errConflict
	}
	n := end - start + 1
	resp := &http.Response{StatusCode: 206, Header: make(http.Header), ContentLength: n}
	resp.Header.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, end, size))
	const split = int64(4<<30) + 17
	if start < split && end >= split {
		n = split - start
	}
	if start == split {
		w.resumed.Store(true)
	}
	resp.Body = io.NopCloser(io.NewSectionReader(patternedFile{}, start, n))
	return resp, id, nil
}

func TestReadbackPastFourGiB(t *testing.T) {
	const size = int64(4<<30) + mib + 31
	h := sha256.New()
	if n, e := io.Copy(h, io.NewSectionReader(patternedFile{}, 0, size)); e != nil || n != size {
		t.Fatal("fixture", e)
	}
	w := new(largeWeb)
	j := Job{RemoteID: "112", Size: size, Video: fmt.Sprintf("%x", h.Sum(nil))}
	got, err := (remote{web: w}).verify(t.Context(), j)
	if err != nil || got != j.RemoteID || !w.resumed.Load() || w.requests.Load() != 4 || w.writes != 0 {
		t.Fatalf("readback failed: %v, requests=%d", err, w.requests.Load())
	}
}

func TestLowMemoryReadback(t *testing.T) {
	j := Job{Size: 4 << 30}
	if parallelReadback(j, 256*mib-1) || !parallelReadback(j, 256*mib) || !parallelReadback(j, -1) {
		t.Fatal("memory threshold")
	}
	j.Attempts = 1
	if parallelReadback(j, 4<<30) {
		t.Fatal("parallel retry")
	}
}

func TestPartialArtRetryAndCacheEviction(t *testing.T) {
	l, target, items := scanFixture(t, 40)
	ctx := t.Context()
	_, err := l.db.Exec("INSERT INTO art_enabled VALUES(?,?)", target.key, "enabled")
	must(t, err)
	var id string
	must(t, l.db.QueryRow("SELECT video FROM indexed_media ORDER BY video LIMIT 1").Scan(&id))
	out := artwork{Video: Video{ID: id, Width: 320, Height: 180}, cover: []byte("cover"), retry: true}
	must(t, l.saveArt(ctx, id, "enabled", out))
	var due, stored int64
	must(t, l.db.QueryRow("SELECT due,bytes FROM art_jobs WHERE video=?", id).Scan(&due, &stored))
	if due <= 1 || stored != 5 {
		t.Fatal("missing retry or cover")
	}
	out.retry = false
	out.cover = nil
	out.clip = []byte("clip")
	must(t, l.saveArt(ctx, id, "enabled", out))
	must(t, l.db.QueryRow("SELECT due,bytes FROM art_jobs WHERE video=?", id).Scan(&due, &stored))
	if due != 0 || stored != 9 {
		t.Fatal("completion lost prior cover")
	}
	_, err = l.db.Exec("INSERT OR IGNORE INTO art_jobs SELECT video,10,0 FROM indexed_media")
	must(t, err)
	_, err = l.db.Exec("UPDATE art_age SET created=0")
	must(t, err)
	must(t, l.evict(ctx, artBlock+1))
	var retained int
	must(t, l.db.QueryRow("SELECT count(*) FROM art_jobs WHERE bytes>0").Scan(&retained))
	if retained != len(items)-32 {
		t.Fatal("unexpected batch size", retained)
	}
}

func TestReadbackTailReuseAndCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	for _, size := range []int{16 << 20, 8 << 20, 9<<20 + 1} {
		data := make([]byte, size)
		data[size-1] = byte(size >> 20)
		j := Job{RemoteID: "112", Video: fmt.Sprintf("%x", sha256.Sum256(data)), Size: int64(size)}
		r := remote{web: &readbackFixture{memoryWeb{payload: data}}}
		if got, e := r.verify(ctx, j); e != nil || got != j.RemoteID {
			t.Fatal("bad tail reuse", e)
		}
		data[size-1] ^= 1
		if got, e := r.verify(ctx, j); !errors.Is(e, errConflict) || got != "" {
			t.Fatal("changed tail accepted")
		}
	}
	cancel()
	path := filepath.Join(t.TempDir(), "file")
	must(t, os.WriteFile(path, []byte("hello"), 0600))
	if !errors.Is(verifyLocal(ctx, path, "", 5), context.Canceled) {
		t.Fatal("cancelled hash continued")
	}
}

func TestPauseStopsNewPreviewReads(t *testing.T) {
	l := openTest(t, t.TempDir())
	f := mountFixture(t, l, "NAS", make([]byte, 3*artBlock))
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	a := readerFixture(t, l, f)
	_, err := a.readBlock(0)
	must(t, err)
	postControl(t, l, 1, "pause", 303)
	if _, err = a.readBlock(artBlock); !errors.Is(err, errLimit) || f.reads.Load() != 1 || artUsage(t, l) != artBlock {
		t.Fatal("paused preview requested another block")
	}
	must(t, l.saveArt(t.Context(), a.job.Video, a.token, artwork{}))
	var count int
	must(t, l.db.QueryRow("SELECT count(*) FROM art_jobs").Scan(&count))
	if count != 0 {
		t.Fatal("pause must not schedule failure cooldown")
	}
	postControl(t, l, 2, "resume", 303)
	_, err = readerFixture(t, l, f).readBlock(artBlock)
	must(t, err)
}

func TestSmartPressureSkipsPausedAndQueued(t *testing.T) {
	l := openTest(t, t.TempDir())
	dav(t, l)
	p := config("FIRST", "smart", true)
	p.Budget = 400
	must(t, l.Configure(t.Context(), p))
	for i := range 3 {
		id := fmt.Sprintf("%064x", i+1)
		_, e := l.db.Exec("INSERT INTO videos VALUES(?,?,100,0,1,1,'vp8','video/webm',1,NULL)", id, id)
		must(t, e)
		_, e = l.db.Exec("INSERT INTO archives(video,target,name,state,release) VALUES(?,'FIRST',?,'waiting',1)", id, id)
		must(t, e)
		if i == 0 {
			_, e = l.db.Exec("INSERT INTO archive_pauses(video) VALUES(?)", id)
			must(t, e)
		}
	}
	for range 2 {
		if !errors.Is(l.checkBudget(t.Context(), 150), errBudget) {
			t.Fatal("budget bypass")
		}
	}
	for i, want := range []string{"waiting", "queued", "waiting"} {
		if j := jobFor(t, l, fmt.Sprintf("%064x", i+1)); j.State != want {
			t.Errorf("job %d: got %s want %s", i, j.State, want)
		}
	}
}

type flakyArtCDN struct {
	*art115
	code     int
	requests int
}

func (s *flakyArtCDN) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Host == "mock.115.com" {
		s.requests++
		if s.requests == 2 {
			w := httptest.NewRecorder()
			w.WriteHeader(s.code)
			return w.Result(), nil
		}
	}
	return s.art115.RoundTrip(r)
}

func TestCachedPreviewRetry(t *testing.T) {
	for _, code := range []int{503, 429, 403} {
		t.Run(fmt.Sprint(code), func(t *testing.T) {
			l := openTest(t, t.TempDir())
			s := &flakyArtCDN{art115: &art115{list115: &list115{test115: &test115{t: t, data: make([]byte, artBlock*2)}}}, code: code}
			l.transport = s
			t.Setenv("TG2CLOUD_MEDIA_CLOUD_TOKEN", "fixture")
			d := Drive{"CLOUD", "115", "241", true}
			must(t, l.AddDrive(t.Context(), d))
			mountForm(t, l, d, "mount", 0, 303)
			scanOnce(t, l, true)
			mountForm(t, l, d, "enable-art", 1, 303)
			a := readerFixture(t, l, &scanDAV{Drive: d})
			_, err := a.readBlock(0)
			must(t, err)
			_, err = a.readBlock(artBlock)
			if code == 503 {
				if err != nil || s.requests != 3 || s.links != 2 || artUsage(t, l) != artBlock*3 {
					t.Fatal("missing bounded, metered recovery", err, s.requests, s.links)
				}
			} else if err == nil || s.requests != 2 || s.links != 1 {
				t.Fatal("denial retried")
			}
		})
	}
}

type readbackFixture struct{ memoryWeb }

func (w *readbackFixture) Read(_ context.Context, _, id string, size int64, _, span, _ string) (*http.Response, string, error) {
	start, end := int64(0), size-1
	r := &http.Response{StatusCode: 200, Header: make(http.Header)}
	if span != "" {
		var ok bool
		start, end, ok = byteRange(span, size)
		if !ok {
			return nil, "", errConflict
		}
		r.StatusCode = 206
		r.Header.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, end, size))
	}
	r.ContentLength = end - start + 1
	r.Body = io.NopCloser(bytes.NewReader(w.payload[start : end+1]))
	return r, id, nil
}

func BenchmarkLargeReadback(b *testing.B) {
	data := make([]byte, 32<<20)
	data[len(data)-1] = 7
	r := remote{web: &readbackFixture{memoryWeb{payload: data}}}
	j := Job{Video: fmt.Sprintf("%x", sha256.Sum256(data)), Size: int64(len(data)), RemoteID: "112"}
	b.ReportAllocs()
	b.SetBytes(j.Size)
	for b.Loop() {
		if id, e := r.verify(b.Context(), j); e != nil || id != j.RemoteID {
			b.Fatal("verification failed", e)
		}
	}
}

func BenchmarkLocalSeek(b *testing.B) {
	l, e := Open(b.TempDir())
	if e != nil {
		b.Fatal(e)
	}
	defer l.Close()
	data := make([]byte, 8<<20)
	id := fmt.Sprintf("%x", sha256.Sum256(data))
	if e = os.WriteFile(filepath.Join(l.files, id), data, 0600); e != nil {
		b.Fatal(e)
	}
	_, e = l.db.Exec("INSERT INTO videos VALUES(?,?,?,0,1,1,'vp8','video/webm',1,NULL)", id, id, len(data))
	if e != nil {
		b.Fatal(e)
	}
	req := httptest.NewRequest("GET", "/play/"+id, nil)
	req.SetPathValue("id", id)
	req.Header.Set("Range", "bytes=65536-69631")
	b.ReportAllocs()
	for b.Loop() {
		w := httptest.NewRecorder()
		l.play(w, req)
		if w.Code != 206 || w.Body.Len() != 4096 {
			b.Fatal(w.Code)
		}
	}
}
