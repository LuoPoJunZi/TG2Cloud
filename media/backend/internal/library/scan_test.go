package library

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func mountForm(t *testing.T, l *Library, d Drive, op string, rev, status int) {
	t.Helper()
	requestAs(t, l, taskAdmin, "/mounts", url.Values{"name": {d.Name}, "revision": {strconv.Itoa(rev)}, "binding": {mountBinding(d)}, "confirm": {"yes"}, "action": {op}}.Encode(), status)
}
func scanOnce(t *testing.T, l *Library, success bool) {
	t.Helper()
	busy, err := l.scanNext(t.Context())
	if !busy || (err == nil) != success {
		t.Fatalf("scan busy=%v error=%v", busy, err)
	}
}

type scanDAV struct {
	Drive
	fault, reads atomic.Int32
}

func mountFixture(t *testing.T, l *Library, name string, data []byte) *scanDAV {
	f := new(scanDAV)
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Path
		if r.Method == "GET" && p == "/videos/旅行/sample.webm" {
			f.reads.Add(1)
			if f.fault.Load() == 3 {
				w.WriteHeader(200)
				return
			}
			if f.fault.Load() == 4 {
				w.Header().Set("ETag", `"v2"`)
				w.Header().Set("Content-Range", fmt.Sprintf("bytes 0-%d/%d", len(data)-1, len(data)))
				w.WriteHeader(206)
				return
			}
			if r.Header.Get("If-Match") != `"v1"` {
				w.WriteHeader(412)
				return
			}
			w.Header().Set("ETag", `"v1"`)
			http.ServeContent(w, r, "sample.webm", time.Time{}, bytes.NewReader(data))
			return
		}
		if r.Method != "PROPFIND" || r.Header.Get("Depth") != "1" || (p != "/videos/" && p != "/videos/旅行/") {
			t.Error("unexpected cloud operation")
			w.WriteHeader(405)
			return
		}
		if p != "/videos/" && f.fault.Load() == 1 {
			w.WriteHeader(503)
			return
		}
		w.WriteHeader(207)
		fmt.Fprint(w, `<multistatus xmlns="DAV:">`)
		add := func(path string, dir bool) {
			c := ""
			if dir {
				c = "<collection/>"
			}
			fmt.Fprintf(w, `<response><href>%s</href><propstat><prop><resourcetype>%s</resourcetype><getcontentlength>%d</getcontentlength><getetag>"v1"</getetag></prop><status>HTTP/1.1 200 OK</status></propstat></response>`, (&url.URL{Path: path}).EscapedPath(), c, len(data))
		}
		add(p, true)
		if p == "/videos/" {
			add(p+"旅行/", true)
			add(p+".uploading-sample.mp4", false)
			add(p+"info.txt", false)
		} else if f.fault.Load() != 2 {
			add(p+"sample.webm", false)
		}
		fmt.Fprint(w, "</multistatus>")
	}))
	t.Cleanup(s.Close)
	t.Setenv("TG2CLOUD_MEDIA_"+name+"_USER", "tester")
	t.Setenv("TG2CLOUD_MEDIA_"+name+"_PASSWORD", "test-password")
	f.Drive = Drive{name, "webdav", s.URL + "/videos", true}
	must(t, l.AddDrive(t.Context(), f.Drive))
	mountForm(t, l, f.Drive, "mount", 0, 303)
	scanOnce(t, l, true)
	return f
}
func mountedID(t *testing.T, l *Library, name string) string {
	var id string
	must(t, l.db.QueryRow("SELECT id FROM catalog WHERE mount=?", name).Scan(&id))
	return id
}
func TestMountedLifecycle(t *testing.T) {
	l := openTest(t, t.TempDir())
	f := mountFixture(t, l, "NAS", []byte("0123456789"))
	g := mountFixture(t, l, "DISK", []byte("abcdefghi"))
	id := mountedID(t, l, "NAS")
	dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "daily", true)))
	if l.Queue(t.Context(), id) == nil {
		t.Fatal("read-only media entered archive queue")
	}
	other := mountedID(t, l, g.Name)
	var usage int64
	must(t, l.db.QueryRow(usageSQL).Scan(&usage))
	if id == other || f.reads.Load() != 0 || usage != 0 || l.RemoveDrive(t.Context(), f.Name) == nil {
		t.Fatal("mount isolation")
	}
	viewer := identity{Name: "guest", Role: "viewer"}
	requestAs(t, l, viewer, "/mounts", "", 403)
	requestAs(t, l, viewer, "/mounts", "action=off", 403)
	requestAs(t, l, taskAdmin, "/mounts", "action=mount&name=NAS&binding="+mountBinding(f.Drive)+"&revision=1", 400)
	body := requestAs(t, l, viewer, "/?view=mounted&mount=NAS&q=sample", "", 200)
	if !strings.Contains(body, "mount=DISK") || !strings.Contains(body, "全部 <small>1</small>") {
		t.Fatal("missing source selector or wrong category count")
	}
	if !strings.Contains(body, id) || strings.Contains(body, other) || strings.Contains(body, f.Folder) {
		t.Fatal("filtered viewer")
	}
	play := func(code int) {
		w := get(handler(t, l), "/play/"+id, "bytes=3-6")
		if w.Code != code || code == 206 && w.Body.String() != "3456" {
			t.Fatalf("range %d", w.Code)
		}
	}
	play(206)
	mountForm(t, l, f.Drive, "refresh", 1, 303)
	mountForm(t, l, f.Drive, "off", 1, 409)
	f.fault.Store(1)
	scanOnce(t, l, false)
	play(206)
	if !strings.Contains(requestAs(t, l, taskAdmin, "/mounts", "", 200), "保留上次索引") {
		t.Fatal("failed scan")
	}
	for _, mode := range []int32{2, 0, 0} {
		f.fault.Store(mode)
		_, err := l.db.Exec("UPDATE mounts SET due=0 WHERE target='NAS'")
		must(t, err)
		scanOnce(t, l, true)
		if mode == 2 {
			play(404)
		} else if mountedID(t, l, "NAS") != id {
			t.Fatal("unstable ID")
		}
	}
	mountForm(t, l, f.Drive, "off", 2, 303)
	play(404)
	if mountedID(t, l, g.Name) != other {
		t.Fatal("unrelated drive")
	}
	must(t, l.RemoveDrive(t.Context(), f.Name))
}
func TestMountRestartAndStop(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	f := mountFixture(t, l, "NAS", []byte("123456"))
	id := mountedID(t, l, f.Name)
	var scope scanTarget
	scope.Drive = f.Drive
	must(t, l.db.QueryRow("UPDATE mounts SET state='scanning' RETURNING key,revision").Scan(&scope.key, &scope.revision))
	must(t, l.Close())
	l = openTest(t, root)
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	done := make(chan struct{})
	go func() { defer close(done); l.scanLoop(ctx) }()
	defer func() { cancel(); <-done }()
	for {
		var state string
		must(t, l.db.QueryRow("SELECT state FROM mounts").Scan(&state))
		if state == "ready" {
			break
		}
		if ctx.Err() != nil {
			t.Fatalf("restart left scan %s", state)
		}
		time.Sleep(15 * time.Millisecond)
	}
	cancel()
	<-done
	if mountedID(t, l, f.Name) != id {
		t.Fatal("lost index on restart")
	}
	_, err := l.db.Exec("UPDATE mounts SET state='scanning'")
	must(t, err)
	mountForm(t, l, f.Drive, "off", 1, 303)
	if _, err = l.discover(t.Context(), scope); !errors.Is(err, errScope) {
		t.Fatal("continued reading stopped mount")
	}
	if !errors.Is(l.publishScan(t.Context(), scope, nil, 0), errScope) {
		t.Fatal("published stale scan")
	}
}

func TestDAVScope(t *testing.T) {
	u, _ := url.Parse("https://example.invalid/base/")
	for _, s := range []string{"https://other.invalid/base/a", "/base/../a", "/base/a%2fb", "/base/%252e%252e", "/base2/a", "/base/a?x=1", "//other.invalid/base/a"} {
		if _, err := davChild(u, s); err == nil {
			t.Fatal(s)
		}
	}
}

type list115 struct {
	*test115
	moved bool
}

func (s *list115) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Path != "/open/ufile/files" {
		return s.test115.RoundTrip(r)
	}
	w := httptest.NewRecorder()
	switch r.URL.Query().Get("cid") {
	case "241":
		if s.moved {
			fmt.Fprint(w, `{"state":true,"code":0,"count":0,"data":[]}`)
		} else {
			fmt.Fprint(w, `{"state":true,"code":0,"count":1,"data":[{"fid":"42","pid":"241","fn":"films","fc":"0"}]}`)
		}
	case "42":
		fmt.Fprint(w, `{"state":true,"code":0,"count":1,"data":[{"fid":"123","pid":"42","fn":"clip.mp4","fc":"1","fs":5,"pc":"example","sha1":"0123456789012345678901234567890123456789"}]}`)
	default:
		s.t.Fatal("outside mount")
	}
	return w.Result(), nil
}
func TestMounted115(t *testing.T) {
	l := openTest(t, t.TempDir())
	s := &list115{test115: &test115{t: t, data: []byte("hello")}}
	l.transport = s
	t.Setenv("TG2CLOUD_MEDIA_CLOUD_TOKEN", "fixture")
	d := Drive{"CLOUD", "115", "241", true}
	must(t, l.AddDrive(t.Context(), d))
	mountForm(t, l, d, "mount", 0, 303)
	scanOnce(t, l, true)
	p := "/play/" + mountedID(t, l, d.Name)
	w := get(handler(t, l), p, "")
	if w.Code != 302 || w.Header().Get("Location") != "https://mock.115.com/media" {
		t.Fatalf("redirect %d", w.Code)
	}
	s.moved = true
	if get(handler(t, l), p, "").Code != 503 || s.writes != 0 {
		t.Fatal("escaped mount")
	}
}
