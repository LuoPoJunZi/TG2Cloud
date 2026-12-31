//go:build browser

package library

import (
	"bytes"
	"context"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
)

// Some Windows hosts allocate ephemeral ports in Chromium's restricted
// range (observed ERR_UNSAFE_PORT on 1723). Keep browser protections on.
func browserServer(t *testing.T, l *Library, public bool) *httptest.Server {
	t.Helper()
	server := httptest.NewUnstartedServer(nil)
	if server.Listener.Addr().(*net.TCPAddr).Port == 1723 {
		defer server.Listener.Close()
		server = httptest.NewUnstartedServer(nil)
	}
	if public {
		h, err := l.PublicHandler(server.Listener.Addr().String(), password)
		must(t, err)
		server.Config.Handler = h
		server.StartTLS()
	} else {
		server.Config.Handler = handler(t, l)
		server.Start()
	}
	return server
}

func TestRecoveryBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 90*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	data, err := os.ReadFile(newSample(t, "recover.webm"))
	must(t, err)
	l.transport = &art115{list115: &list115{test115: &test115{t: t, data: data}}}
	t.Setenv("TG2CLOUD_MEDIA_CLOUD_TOKEN", "fixture")
	d := Drive{"CLOUD", "115", "241", true}
	must(t, l.AddDrive(ctx, d))
	mountForm(t, l, d, "mount", 0, 303)
	scanOnce(t, l, true)
	id := mountedID(t, l, d.Name)
	_, err = l.db.Exec("UPDATE videos SET mime='video/webm' WHERE id=?", id)
	must(t, err)
	// Redirect only the synthetic CDN link to a local endpoint.
	h := handler(t, l)
	var failures atomic.Int32
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "POST" && r.URL.Path == "/simulate-expiry" {
			switch r.URL.Query().Get("count") {
			case "1":
				failures.Store(1)
			case "10":
				failures.Store(10)
			default:
				failures.Store(0)
			}
			w.WriteHeader(204)
			return
		}
		if r.URL.Path == "/fixture" {
			w.Header().Set("Cache-Control", "no-store")
			if failures.Add(-1) >= 0 {
				http.Error(w, "expired", 403)
				return
			}
			http.ServeContent(w, r, "clip.webm", time.Time{}, bytes.NewReader(data))
			return
		}
		if r.URL.Path == "/play/"+id && r.URL.RawQuery == "" {
			rec := httptest.NewRecorder()
			h.ServeHTTP(rec, r)
			if rec.Code == 302 && rec.Header().Get("Location") == "https://mock.115.com/media" {
				w.Header().Set("Cache-Control", "no-store")
				http.Redirect(w, r, fmt.Sprintf("/fixture?request=%d", time.Now().UnixNano()), 302)
				return
			}
			if rec.Code == 401 {
				w.Header().Set("WWW-Authenticate", rec.Header().Get("WWW-Authenticate"))
				w.WriteHeader(401)
				return
			}
			http.Error(w, "unexpected source", 503)
			return
		}
		h.ServeHTTP(w, r)
	}))
	defer s.Close()
	checkBrowser(t, ctx, "recovery.cjs", s.URL+"/watch/"+id)
}

func TestResponsiveBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 120*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	src := newSample(t, "views.webm")
	data, err := os.ReadFile(src)
	must(t, err)
	cover := poster(ctx, src, 3000)
	now := time.Now().Unix()
	for i := 1; i <= 26; i++ {
		id := fmt.Sprintf("%064x", i)
		must(t, os.WriteFile(filepath.Join(l.files, id), data, 0600))
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,?,3000,320,180,'vp8','video/webm',?,?)", id, fmt.Sprintf("影像档案 · %02d — 环湖徒步与清晨日出 / 这一段很长的标题用于检查手机排版.webm", i), len(data), now-100+int64(i), cover)
		must(t, err)
		_, err = l.db.Exec("INSERT INTO labels VALUES(?,'',?,1)", id, fmt.Sprintf("旅行记录 %02d", i%8))
		must(t, err)
	}
	s := browserServer(t, l, false)
	defer s.Close()
	checkBrowser(t, ctx, "responsive.cjs", s.URL)
}

func TestControlBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 90*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	f := mountFixture(t, l, "NAS", []byte("test"))
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	_, err := l.db.Exec("INSERT INTO art_jobs SELECT video,0,unixepoch()+3600 FROM indexed_media")
	must(t, err)
	s := browserServer(t, l, false)
	defer s.Close()
	checkBrowser(t, ctx, "control.cjs", s.URL)
}

func TestMountBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 60*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	data, err := os.ReadFile(newSample(t, "film.webm"))
	must(t, err)
	f := mountFixture(t, l, "NAS", data)
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	if busy, err := l.artNext(ctx); !busy || err != nil {
		t.Fatalf("generate: %v", err)
	}
	s := browserServer(t, l, false)
	defer s.Close()
	checkBrowser(t, ctx, "mounts.cjs", s.URL)
}

func TestTasksBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 90*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	dav(t, l)
	must(t, l.Configure(ctx, config("FIRST", "daily", true)))
	for i, title := range []string{"雪山与湖泊 · 清晨", "海边日落", "旅途随拍 · 山间公路", "城市夜景", "雨后森林", "河流与峡谷"} {
		id := fmt.Sprintf("%064x", i+1)
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,1073741824,60000,1920,1080,'h264','video/mp4',?,NULL)", id, title, i)
		must(t, err)
		must(t, l.Queue(ctx, id))
		if i < 2 {
			l.active[i] = id
			tracker := new(meter.Tracker)
			l.meters[i] = tracker
			c := meter.Track(ctx, tracker)
			meter.Begin(c, []string{"upload", "verify"}[i])
			if i == 0 {
				meter.Restore(c, 128<<20)
			}
			meter.VerifiedBytes(c, []int{365000000, 883000000}[i])
		}
		if i == 2 || i == 3 {
			_, err = l.db.Exec("UPDATE archives SET state='verify',error='transfer',attempts=1,due=? WHERE video=?", time.Now().Unix()+600, id)
			must(t, err)
		}
	}
	s := browserServer(t, l, false)
	defer s.Close()
	checkBrowser(t, ctx, "tasks.cjs", s.URL)
}

func TestTelegramBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 60*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	l.panel.paired = true
	l.panel.latest = sampleBot()
	l.panel.latest.Controls = 1
	l.panel.latest.Plans = []pendingPlan{{ID: 27, Revision: 1, Title: "自然影像 · 山谷清晨和湖边漫步.webm", Source: "自然摄影交流群", Size: 132 << 20, Expires: time.Now().Unix() + 3600, Stamp: fmt.Sprintf("%064x", 27), Listener: true}}
	s := browserServer(t, l, false)
	defer s.Close()
	checkBrowser(t, ctx, "telegram.cjs", s.URL)
}

func TestLibraryBrowser(t *testing.T) {
	testPlayback(t, false)
}

func TestArchivedBrowser(t *testing.T) {
	testPlayback(t, true)
}

func testPlayback(t *testing.T, archive bool) {
	ctx, cancel := context.WithTimeout(t.Context(), 60*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	if archive {
		dav(t, l)
		must(t, l.Configure(ctx, config("FIRST", "instant", true)))
	}
	if !archive {
		importTest(t, l, newSample(t, "日落延时 · 拍摄练习.mp4"))
	}
	v := importTest(t, l, newSample(t, "示例视频 · 第一课.webm"))
	if archive {
		step(t, l, morning, true)
		if jobFor(t, l, v.ID).State != "remote" {
			t.Fatal("expected remote only")
		}
	}
	server := browserServer(t, l, false)
	defer server.Close()
	checkBrowser(t, ctx, "library.cjs", server.URL)
}

func TestLoginBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 90*time.Second)
	defer cancel()
	l := openTest(t, t.TempDir())
	l.transport = &webFixture{t: t, uid: "12", status: 2, mkdirCase: "later"}
	importTest(t, l, newSample(t, "video.webm"))
	server := browserServer(t, l, true)
	defer server.Close()
	checkBrowser(t, ctx, "login.cjs", server.URL)
}
func checkBrowser(t *testing.T, ctx context.Context, script, origin string) {
	cmd := exec.CommandContext(ctx, "node", "testdata/"+script, origin)
	cmd.Env = []string{"TEST_PASSWORD=" + password}
	for _, k := range []string{"PATH", "NODE_PATH", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA", "TEMP", "TMP", "HOME", "LANG", "ProgramFiles", "ProgramFiles(x86)", "MEDIA_TEST_SCREENSHOTS"} {
		if v, ok := os.LookupEnv(k); ok {
			cmd.Env = append(cmd.Env, k+"="+v)
		}
	}
	out, err := cmd.CombinedOutput()
	t.Log(string(out))
	if err != nil {
		t.Fatal(err)
	}
}
