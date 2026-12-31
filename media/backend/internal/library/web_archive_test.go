package library

import (
	"bytes"
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

type memoryWeb struct {
	payload []byte
	writes  int
	fault   string
}

type delayedProbe struct {
	memoryWeb
	failure error
	probes  int
	always  bool
}

func (m *delayedProbe) Read(ctx context.Context, name, id string, size int64, method, span, ua string) (*http.Response, string, error) {
	if span == "bytes=0-0" {
		m.probes++
		if m.probes == 1 || m.always {
			return nil, "", m.failure
		}
	}
	return m.memoryWeb.Read(ctx, name, id, size, method, span, ua)
}

func TestWebFirstByteTimeout(t *testing.T) {
	data := []byte("isolated probe fixture")
	for _, tc := range []struct {
		name, id string
		failure  error
		always   bool
		probes   int
		success  bool
	}{
		{"recover", "112", context.DeadlineExceeded, false, 2, true},
		{"bounded", "112", context.DeadlineExceeded, true, 2, false},
		{"no receipt", "", context.DeadlineExceeded, false, 1, false},
		{"limited", "112", p115.ResponseError(429), false, 1, false},
		{"auth", "112", p115.ErrReauthorize, false, 1, false},
		{"missing", "112", p115.ErrAbsent, false, 1, false},
		{"cancelled", "112", context.Canceled, false, 1, false},
		{"wrong hash", "112", context.DeadlineExceeded, false, 2, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m := &delayedProbe{memoryWeb: memoryWeb{payload: data}, failure: tc.failure, always: tc.always}
			j := Job{RemoteID: tc.id, Video: fmt.Sprintf("%x", sha256.Sum256(data)), Size: int64(len(data))}
			if tc.name == "wrong hash" {
				j.Video = ""
			}
			id, err := (remote{web: m}).verify(t.Context(), j)
			if m.probes != tc.probes || m.writes != 0 || (err == nil) != tc.success || tc.success && id != tc.id {
				t.Fatalf("probes=%d writes=%d success=%v", m.probes, m.writes, err == nil)
			}
		})
	}
}

func (m *memoryWeb) Put(_ context.Context, _ string, f *os.File, n int64, sum string) (string, error) {
	m.writes++
	if m.fault == "before" {
		return "", p115.ErrUncertain
	}
	m.payload = make([]byte, n)
	if _, err := f.ReadAt(m.payload, 0); err != nil {
		return "", err
	}
	if fmt.Sprintf("%X", sha1.Sum(m.payload)) != sum {
		return "", errors.New("incorrect upload digest")
	}
	if m.fault == "lost" {
		return "", p115.ErrUncertain
	}
	return "112", nil
}
func (m *memoryWeb) Read(_ context.Context, name, id string, size int64, method, span, ua string) (*http.Response, string, error) {
	if m.fault == "expired" {
		return nil, "", p115.ErrReauthorize
	}
	if m.fault == "limited" {
		return nil, "", p115.ResponseError(429)
	}
	if len(m.payload) == 0 || m.fault == "delayed" {
		return nil, "", p115.ErrAbsent
	}
	if id != "" && id != "112" {
		return nil, "", p115.ErrWebConflict
	}
	data := bytes.Clone(m.payload)
	r := &http.Response{StatusCode: 200, Header: http.Header{}}
	if span == "bytes=0-0" && m.fault != "range" {
		r.StatusCode = 206
		r.Header.Set("Content-Range", fmt.Sprintf("bytes 0-0/%d", size))
		data = data[:1]
	} else if m.fault == "corrupt" {
		data[len(data)/2] ^= 1
	}
	r.Body = io.NopCloser(bytes.NewReader(data))
	r.ContentLength = int64(len(data))
	return r, "112", nil
}

func TestCookieArchiveRecovery(t *testing.T) {
	clip := newSample(t, "fixture.webm")
	for _, fault := range []string{"lost", "before", "range", "corrupt", "expired", "limited", "keep", "clean"} {
		t.Run(fault, func(t *testing.T) {
			root := t.TempDir()
			ctx := t.Context()
			l := openTest(t, root)
			fixture := &webFixture{t: t, uid: "12", status: 2}
			l.transport = fixture
			h := handler(t, l)
			drivePost(t, h, "action=poll&session="+startWebTest(t, h, ""), "测试视频")
			drivePost(t, h, "action=select&account=web115:12&parent=0&offset=0&folder=91&name=TV", "上传目录已绑定")
			must(t, l.Configure(ctx, config("TV", "instant", fault != "keep")))
			v := importTest(t, l, clip)
			path := filepath.Join(l.files, v.ID)
			m := &memoryWeb{fault: fault}
			now := morning
			run := func(fail bool) Job {
				t.Helper()
				id, e := l.next(ctx, now)
				must(t, e)
				if id != v.ID {
					t.Fatal("not scheduled", id)
				}
				j := jobFor(t, l, id)
				if j.Kind != "115web" || j.Folder != "91" {
					t.Fatal("wrong binding")
				}
				if real, e := l.connect(ctx, j.Drive); e != nil || real.web == nil || real.native != nil {
					t.Fatal("wrong driver", e)
				}
				busy, e := l.processArchive(ctx, now, j, remote{web: m})
				if !busy || (e != nil) != fail {
					t.Fatal("unexpected result", e)
				}
				j = jobFor(t, l, id)
				if fail {
					must(t, verifyExisting(path, id, j.Size))
					if j.Verified != 0 || j.Due <= now.Unix() {
						t.Fatal("failed task not preserved")
					}
					now = time.Unix(j.Due+1, 0)
				}
				return j
			}
			if fault != "keep" && fault != "clean" {
				j := run(true)
				if fault == "expired" && j.Error != "authorization" || fault == "limited" && j.Error != "limited" || fault == "corrupt" && j.Error != "verification" {
					t.Fatal("failure classification", j.Error)
				}
				must(t, l.Close())
				l = openTest(t, root)
				l.transport = fixture
				if fault == "lost" || fault == "before" {
					m.fault = "delayed"
					run(true)
					if m.writes != 1 {
						t.Fatal("retried before second absence")
					}
				}
				m.fault = ""
			}
			j := run(false)
			wantWrites := 1
			if fault == "before" {
				wantWrites = 2
			}
			if j.Verified == 0 || j.RemoteID != "112" || j.Error != "" || m.writes != wantWrites {
				t.Fatal("reconciliation failed", m.writes)
			}
			if fault == "keep" {
				if j.State != "kept" {
					t.Fatal(j.State)
				}
				must(t, verifyExisting(path, j.Video, j.Size))
			} else {
				if _, e := os.Stat(path); !os.IsNotExist(e) || j.State != "remote" {
					t.Fatal("not released after verification", e)
				}
			}
		})
	}
}

func TestCookieExpiredWorker(t *testing.T) {
	l := openTest(t, t.TempDir())
	f := &webFixture{t: t, uid: "12", status: 2}
	l.transport = f
	h := handler(t, l)
	drivePost(t, h, "action=poll&session="+startWebTest(t, h, ""), "测试视频")
	drivePost(t, h, "action=select&account=web115:12&parent=0&offset=0&folder=91&name=TV", "上传目录已绑定")
	must(t, l.Configure(t.Context(), Policy{Target: "TV", Mode: "smart", Budget: 1 << 20, At: "01:00", Release: true}))
	v := importTest(t, l, newSample(t, "test.webm"))
	f.invalid = true
	step(t, l, morning, false)
	if busy, e := l.Tick(t.Context(), morning.Add(time.Hour)); !busy || e == nil {
		t.Fatal("expired cookie not delayed", e)
	}
	j := jobFor(t, l, v.ID)
	if j.Error != "authorization" || j.Verified != 0 {
		t.Fatal(j.Error)
	}
	if _, e := l.unlock(t.Context(), "web115:12"); !errors.Is(e, errAuth) {
		t.Fatal("did not invalidate")
	}
	must(t, verifyExisting(filepath.Join(l.files, j.Video), j.Video, j.Size))
	f.invalid = false
	drivePost(t, h, "action=poll&session="+startWebTest(t, h, "web115:12"), "测试视频")
	if j = jobFor(t, l, v.ID); j.Due != 0 || j.Error != "" {
		t.Fatal("reauthorization did not resume queue")
	}
}
