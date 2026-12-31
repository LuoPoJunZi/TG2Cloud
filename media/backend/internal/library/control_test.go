package library

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func postControl(t *testing.T, l *Library, rev int, action string, code int) {
	t.Helper()
	requestAs(t, l, taskAdmin, "/processing", fmt.Sprintf("revision=%d&action=%s", rev, action), code)
}
func TestControlMigrationPriority(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	f := mountFixture(t, l, "FIRST", []byte("bad media"))
	g := mountFixture(t, l, "SECOND", []byte("test media"))
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	mountForm(t, l, g.Drive, "enable-art", 1, 303)
	id := mountedID(t, l, "FIRST")
	_, err := l.db.Exec("INSERT INTO personal(owner,video,watched) VALUES('guest',?,?)", id, time.Now().UnixMicro())
	must(t, err)
	_, err = l.db.Exec("DROP TRIGGER age_new;DROP TRIGGER age_removed;DROP TRIGGER forget_check;DROP TABLE art_age;DROP TABLE art_config;DROP TABLE checks;PRAGMA user_version=11")
	must(t, err)
	must(t, l.Close())
	l = openTest(t, root)
	c, err := l.controls(ctx)
	must(t, err)
	if c.Capacity*mib != artCache || c.DailyBytes() != artDaily || c.Paused {
		t.Fatal("changed defaults")
	}
	if busy, e := l.artNext(ctx); !busy || e == nil || f.reads.Load() != 1 || g.reads.Load() != 0 {
		t.Fatal("recently watched item not selected first")
	}
	postControl(t, l, 1, "retry", 303)
	body := requestAs(t, l, taskAdmin, "/processing", "", 200)
	if strings.Contains(body, "探测失败") || !strings.Contains(body, "待处理 2") {
		t.Fatal("stale retry state")
	}
}

func TestControlSettings(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	for _, role := range []string{"viewer", "editor"} {
		user := identity{Name: "member", Role: role}
		requestAs(t, l, user, "/processing", "", 403)
		requestAs(t, l, user, "/processing", "revision=1&action=clear&confirm=yes", 403)
	}
	postControl(t, l, 1, "save&daily=0&capacity=16", 400)
	postControl(t, l, 1, "save&daily=16&capacity=1025", 400)
	postControl(t, l, 1, "save&daily=16&capacity=32", 303)
	postControl(t, l, 1, "pause", 409)
	postControl(t, l, 2, "pause", 303)
	f := mountFixture(t, l, "NAS", []byte("1234"))
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	if busy, e := l.artNext(ctx); busy || e != nil || f.reads.Load() != 0 {
		t.Fatal("pause ignored")
	}
	must(t, l.Close())
	l = openTest(t, root)
	c, e := l.controls(ctx)
	must(t, e)
	if !c.Paused || c.Daily != 16 || c.Capacity != 32 {
		t.Fatal(c)
	}
	postControl(t, l, 3, "resume", 303)
	_, e = l.db.Exec("UPDATE art_budget SET day=unixepoch()/86400,used=16*1048576")
	must(t, e)
	if busy, e := l.artNext(ctx); busy || e != nil {
		t.Fatal("daily limit ignored")
	}
	if _, e = readerFixture(t, l, f).readBlock(0); e == nil || f.reads.Load() != 0 {
		t.Fatal("reader ignored limit")
	}
	l.panel.paired = true
	l.panel.latest = botSnapshot{Time: time.Now().Unix(), Queued: 13, Active: 2}
	body := requestAs(t, l, taskAdmin, "/admin", "", 200)
	if !strings.Contains(body, "排队 13") || !strings.Contains(body, "挂载 1") {
		t.Fatal("incorrect metrics")
	}
	if !strings.Contains(requestAs(t, l, taskAdmin, "/processing", "", 200), "今日额度已用完") {
		t.Fatal("missing quota status")
	}
}
func TestControlEviction(t *testing.T) {
	l := openTest(t, t.TempDir())
	ctx := t.Context()
	f := mountFixture(t, l, "NAS", []byte("test"))
	mountForm(t, l, f.Drive, "enable-art", 1, 303)
	a := readerFixture(t, l, f)
	id := a.job.Video
	out := artwork{Video: Video{ID: id, Width: 320, Height: 180}, cover: []byte("cover")}
	must(t, l.saveArt(ctx, id, a.token, out))
	postControl(t, l, 1, "fill", 303)
	must(t, l.saveArt(ctx, id, a.token, artwork{}))
	check := func(n int64) {
		var size int64
		must(t, l.db.QueryRow("SELECT bytes FROM art_jobs WHERE video=?", id).Scan(&size))
		if size != n {
			t.Fatalf("cache bytes %d expected %d", size, n)
		}
	}
	check(5)
	postControl(t, l, 2, "retry", 303)
	must(t, l.saveArt(ctx, id, a.token, out))
	check(5)
	_, e := l.db.Exec("UPDATE art_age SET created=0")
	must(t, e)
	_, e = l.db.Exec("INSERT INTO personal(owner,video,watched) VALUES('a',?,?)", id, time.Now().UnixMicro())
	must(t, e)
	must(t, l.evict(ctx, artBlock+1))
	check(5)
	_, e = l.db.Exec("DELETE FROM personal")
	must(t, e)
	must(t, l.evict(ctx, artBlock+1))
	check(0)
	if busy, e := l.artNext(ctx); e != nil || busy {
		t.Fatal("immediate regeneration after eviction")
	}
	postControl(t, l, 3, "one&video="+id, 303)
	must(t, l.saveArt(ctx, id, a.token, out))
	postControl(t, l, 4, "clear", 400)
	check(5)
	postControl(t, l, 4, "clear&confirm=yes", 303)
	check(0)
	if l.saveArt(ctx, id, a.token, out) == nil {
		t.Fatal("stale generation accepted")
	}
	if get(handler(t, l), "/play/"+id, "bytes=0-1").Code != 206 {
		t.Fatal("lost original")
	}
}
func TestControlCapacity(t *testing.T) {
	c := controls{Capacity: 256, Disk: 1024 * mib, Memory: 1024 * mib, Daily: 128}
	c.adjust()
	if c.Limit != c.Disk/20 || c.Reason != "" {
		t.Fatal(c)
	}
	c.Disk = 20 << 30
	c.Memory = 300 * mib
	c.adjust()
	if c.Limit != 75*mib {
		t.Fatal(c)
	}
	c.Memory = 120 * mib
	c.adjust()
	if c.Reason != "可用内存不足" {
		t.Fatal(c)
	}
	c.Disk = 300 * mib
	c.adjust()
	if c.Reason != "磁盘空间不足" {
		t.Fatal(c)
	}
}
func TestControlQuota(t *testing.T) {
	l := openTest(t, t.TempDir())
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "PROPFIND" || r.Header.Get("Depth") != "0" {
			t.Error("unexpected request")
		}
		w.WriteHeader(207)
		fmt.Fprint(w, `<multistatus xmlns="DAV:"><response><propstat><prop><resourcetype><collection/></resourcetype><quota-used-bytes>2097152</quota-used-bytes><quota-available-bytes>4194304</quota-available-bytes></prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>`)
	}))
	defer s.Close()
	t.Setenv("TG2CLOUD_MEDIA_NAS_USER", "tester")
	t.Setenv("TG2CLOUD_MEDIA_NAS_PASSWORD", "fixture")
	must(t, l.AddDrive(t.Context(), Drive{"NAS", "webdav", s.URL + "/library", true}))
	body := requestAs(t, l, taskAdmin, "/drives", "action=check&name=NAS", 200)
	if !strings.Contains(body, "已用 2.00 MiB") || !strings.Contains(body, "可用 4.00 MiB") {
		t.Fatal("missing quota")
	}
	must(t, l.RemoveDrive(t.Context(), "NAS"))
	var n int
	must(t, l.db.QueryRow("SELECT count(*) FROM checks").Scan(&n))
	if n != 0 {
		t.Fatal("stale connection status")
	}
}
