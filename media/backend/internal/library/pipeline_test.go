package library

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

type delayedWeb struct {
	memoryWeb
	fault   string
	reads   atomic.Int32
	resumed atomic.Bool
}

func (w *delayedWeb) Read(ctx context.Context, name, id string, size int64, method, span, ua string) (*http.Response, string, error) {
	if span == "bytes=0-0" {
		return w.memoryWeb.Read(ctx, name, id, size, method, span, ua)
	}
	w.reads.Add(1)
	start, end := int64(0), size-1
	resp := &http.Response{StatusCode: 200, Header: http.Header{}}
	if span != "" {
		var ok bool
		start, end, ok = byteRange(span, size)
		if !ok {
			return nil, "", errConflict
		}
		resp.StatusCode = 206
		resp.Header.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, end, size))
	}
	data := w.payload[start : end+1]
	if w.fault == "resume" && start > 0 {
		cut := size - min(size/2, 8<<20)
		switch start {
		case cut:
			resp.ContentLength = int64(len(data))
			resp.Body = io.NopCloser(bytes.NewReader(data[:137]))
			return resp, id, nil
		case cut + 137:
			w.resumed.Store(true)
		default:
			return nil, "", errConflict
		}
	}
	if start > 0 {
		switch w.fault {
		case "id":
			id = "99"
		case "range":
			resp.Header.Set("Content-Range", "bytes 0-1/2")
		case "hash":
			data = bytes.Clone(data)
			data[0] ^= 1
		case "limited":
			return nil, "", errLimited
		}
	}
	select {
	case <-ctx.Done():
		return nil, "", ctx.Err()
	case <-time.After(time.Duration(len(data)) * time.Microsecond):
	}
	resp.ContentLength = int64(len(data))
	resp.Body = io.NopCloser(bytes.NewReader(data))
	return resp, id, nil
}

func TestParallelReadback(t *testing.T) {
	data := make([]byte, 12<<20+1)
	data[len(data)-1] = 44
	j := Job{Video: fmt.Sprintf("%x", sha256.Sum256(data)), Size: int64(len(data))}
	for _, fault := range []string{"ok", "id", "range", "hash", "limited", "resume", "retry"} {
		t.Run(fault, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				w := &delayedWeb{memoryWeb: memoryWeb{payload: data}, fault: fault}
				start := time.Now()
				job := j
				if fault == "retry" {
					job.Attempts = 1
				}
				id, err := (remote{web: w}).verify(t.Context(), job)
				elapsed := time.Since(start)
				t.Log("simulated time", elapsed, "read streams", w.reads.Load())
				if fault == "retry" {
					if err != nil || id != "112" || w.reads.Load() != 1 || elapsed != time.Duration(j.Size)*time.Microsecond {
						t.Fatal("expected serial full retry", err)
					}
				} else if fault == "resume" {
					if err != nil || id != "112" || !w.resumed.Load() || w.reads.Load() != 3 {
						t.Fatal("tail not resumed", err)
					}
				} else if fault == "ok" {
					if err != nil || id != "112" || elapsed > 7*time.Second || w.reads.Load() != 2 {
						t.Fatalf("readback %v %v", id, err)
					}
				} else {
					want := errConflict
					if fault == "limited" {
						want = errLimited
					}
					if id != "" || !errors.Is(err, want) {
						t.Fatalf("unsafe verification %q %v", id, err)
					}
				}
			})
		})
	}
}

type heldRequest struct {
	http.RoundTripper
	method  string
	video   string
	entered chan struct{}
	release chan struct{}
	once    atomic.Bool
}

func (h *heldRequest) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.Method == h.method && strings.Contains(req.URL.Path, h.video) && req.Header.Get("Range") == "" && h.once.CompareAndSwap(false, true) {
		close(h.entered)
		select {
		case <-req.Context().Done():
			return nil, req.Context().Err()
		case <-h.release:
		}
	}
	return h.RoundTripper.RoundTrip(req)
}

func TestArchivePipeline(t *testing.T) {
	for _, tc := range []struct {
		method, target string
		parallel       bool
	}{{"PUT", "FIRST", false}, {"GET", "FIRST", true}, {"PUT", "SECOND", true}} {
		t.Run(tc.method+tc.target, func(t *testing.T) {
			l := openTest(t, t.TempDir())
			d := dav(t, l)
			ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
			defer cancel()
			must(t, l.Configure(ctx, config("FIRST", "instant", true)))
			a := importTest(t, l, newSample(t, "one.webm"))
			must(t, l.Configure(ctx, config(tc.target, "instant", false)))
			b := importTest(t, l, newSample(t, "two.mp4"))
			h := &heldRequest{RoundTripper: l.transport, method: tc.method, entered: make(chan struct{}), release: make(chan struct{})}
			l.transport = h
			done := make(chan error, 1)
			go func() { _, err := l.Tick(ctx, morning); done <- err }()
			select {
			case <-h.entered:
			case <-ctx.Done():
				t.Fatal("first job not started")
			}
			second := make(chan bool, 1)
			go func() {
				busy, err := l.Tick(ctx, morning)
				if err != nil {
					t.Error(err)
				}
				second <- busy
			}()
			select {
			case busy := <-second:
				if busy != tc.parallel {
					t.Error("unexpected overlap", busy)
				}
			case <-time.After(2 * time.Second):
				t.Error("queue blocked")
			}
			close(h.release)
			must(t, <-done)
			if !tc.parallel {
				step(t, l, morning, true)
			}
			if d.writes() != 2 || jobFor(t, l, a.ID).State != "remote" || jobFor(t, l, b.ID).State != "kept" {
				t.Fatal("incorrect archive outcome")
			}
		})
	}
}

func TestArchiveSlotsAndAccountCooldown(t *testing.T) {
	l := openTest(t, t.TempDir())
	dav(t, l)
	ctx := t.Context()
	var ids []string
	for i, target := range []string{"FIRST", "SECOND", "FIRST"} {
		must(t, l.Configure(ctx, config(target, "instant", false)))
		data := bytes.Repeat([]byte{byte(i)}, 2048)
		id := fmt.Sprintf("%x", sha256.Sum256(data))
		ids = append(ids, id)
		must(t, os.WriteFile(filepath.Join(l.files, id), data, 0600))
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,2048,1,1,1,'vp8','video/webm',1,NULL)", id, "test.webm")
		must(t, err)
		must(t, l.Queue(ctx, id))
	}
	l.active = [2]string{ids[0], ids[1]}
	step(t, l, morning, false)
	l.active[1] = ""
	_, err := l.db.Exec("INSERT INTO bindings VALUES('FIRST','web115:12','a'),('SECOND','web115:12','b')")
	must(t, err)
	step(t, l, morning, false)
	l.active[0] = ""
	j := jobFor(t, l, ids[0])
	if l.fail(ctx, j, morning, errLimited) == nil {
		t.Fatal("expected cooldown")
	}
	step(t, l, morning.Add(299*time.Second), false)
	id, err := l.next(ctx, morning.Add(300*time.Second))
	must(t, err)
	if id != ids[1] {
		t.Fatal("second folder did not resume")
	}
}

func TestArchiveServiceOverlapAndRestart(t *testing.T) {
	l := openTest(t, t.TempDir())
	d := dav(t, l)
	ctx := t.Context()
	must(t, l.Configure(ctx, config("FIRST", "instant", true)))
	first := importTest(t, l, newSample(t, "one.webm"))
	second := importTest(t, l, newSample(t, "two.mp4"))
	path := filepath.Join(l.files, first.ID)
	stopped, stop := context.WithCancel(ctx)
	stop()
	if !errors.Is(verifyLocal(stopped, path, first.ID, first.Size), context.Canceled) {
		t.Fatal("local hash ignored cancellation")
	}
	h := &heldRequest{RoundTripper: l.transport, method: "GET", video: first.ID, entered: make(chan struct{}), release: make(chan struct{})}
	l.transport = h
	service, cancel := context.WithTimeout(ctx, 10*time.Second)
	done := make(chan struct{})
	go func() { defer close(done); l.Run(service) }()
	defer func() { cancel(); <-done }()
	select {
	case <-h.entered:
	case <-service.Done():
		t.Fatal("no readback")
	}
	for jobFor(t, l, second.ID).State != "remote" {
		select {
		case <-time.After(20 * time.Millisecond):
		case <-service.Done():
			t.Fatal("second job blocked by verification")
		}
	}
	cancel()
	<-done
	j := jobFor(t, l, first.ID)
	if j.RemoteID == "" || j.Verified != 0 || j.State != "verify" || d.writes() != 2 {
		t.Fatal("lost pending readback", j.State)
	}
	must(t, verifyExisting(path, first.ID, first.Size))
	step(t, l, time.Now(), true)
	if jobFor(t, l, first.ID).State != "remote" || d.writes() != 2 {
		t.Fatal("did not reconcile without reupload")
	}
}
