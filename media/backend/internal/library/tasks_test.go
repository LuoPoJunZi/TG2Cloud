package library

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

var taskAdmin = identity{Name: "admin", Role: "admin"}

func taskList(t *testing.T, l *Library, query string) taskPage {
	t.Helper()
	var out taskPage
	body := requestAs(t, l, taskAdmin, "/api/tasks?"+query, "", 200)
	must(t, json.Unmarshal([]byte(body), &out))
	return out
}
func changeJobs(t *testing.T, l *Library, action string, want int, rows ...taskRow) {
	t.Helper()
	var tokens []string
	for _, r := range rows {
		tokens = append(tokens, r.Token)
	}
	var counts map[string]int
	form := url.Values{"action": {action}, "items": {strings.Join(tokens, ",")}}
	must(t, json.Unmarshal([]byte(requestAs(t, l, taskAdmin, "/api/tasks", form.Encode(), 200)), &counts))
	if counts["changed"] != want || counts["skipped"] != len(rows)-want {
		t.Fatal(action, counts)
	}
}

func TestTaskBatchAndRestart(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	dav(t, l)
	a := importTest(t, l, newSample(t, "one.webm"))
	b := importTest(t, l, newSample(t, "two.mp4"))
	rows := taskList(t, l, "filter=local").Items
	if len(rows) != 2 {
		t.Fatal(rows)
	}
	changeJobs(t, l, "queue", 0, rows...)
	must(t, l.Configure(ctx, config("FIRST", "daily", false)))
	changeJobs(t, l, "queue", 0, rows...)
	rows = taskList(t, l, "filter=local").Items
	changeJobs(t, l, "queue", 2, rows...)
	changeJobs(t, l, "queue", 0, rows...)
	jobs := taskList(t, l, "filter=waiting").Items
	changeJobs(t, l, "pause", 1, jobs[0])
	changeJobs(t, l, "pause", 1, jobs...)
	must(t, l.Close())
	l = openTest(t, root)
	step(t, l, morning, false)
	paused := taskList(t, l, "filter=paused").Items
	if len(paused) != 2 {
		t.Fatal(paused)
	}
	must(t, l.Configure(ctx, config("SECOND", "instant", true)))
	changeJobs(t, l, "resume", 2, paused...)
	step(t, l, morning, true)
	step(t, l, morning, true)
	done := taskList(t, l, "filter=done").Items
	if len(done) != 2 {
		t.Fatal(done)
	}
	for _, id := range []string{a.ID, b.ID} {
		j := jobFor(t, l, id)
		if j.State != "kept" || j.Release || j.Drive.Name != "FIRST" {
			t.Fatal(j)
		}
	}
	changeJobs(t, l, "retry", 0, done...)
	changeJobs(t, l, "pause", 0, done...)
	if len(taskList(t, l, "q=one").Items) != 1 {
		t.Fatal("search")
	}
}

func TestTaskRetryReconciles(t *testing.T) {
	l := openTest(t, t.TempDir())
	d := dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
	v := importTest(t, l, newSample(t, "lost.mp4"))
	d.set("lost")
	if _, err := l.Tick(t.Context(), time.Now()); err == nil {
		t.Fatal("missing error")
	}
	rows := taskList(t, l, "filter=failed").Items
	if len(rows) != 1 || rows[0].State != "verify" {
		t.Fatal(rows)
	}
	changeJobs(t, l, "retry", 1, rows...)
	changeJobs(t, l, "retry", 0, rows...)
	d.set("")
	step(t, l, time.Now(), true)
	if d.writes() != 1 || jobFor(t, l, v.ID).State != "remote" {
		t.Fatal("unsafe resubmission")
	}
	for _, reason := range []error{errLimited, errAuth} {
		fresh := importTest(t, l, newSample(t, "cooldown.webm"))
		j := jobFor(t, l, fresh.ID)
		if l.fail(t.Context(), j, time.Now(), reason) == nil {
			t.Fatal("expected error")
		}
		changeJobs(t, l, "retry", 0, taskList(t, l, "filter=failed").Items...)
		if jobFor(t, l, j.Video).Due <= time.Now().Unix() {
			t.Fatal("cooldown bypassed")
		}
	}
}

type heldUpload struct {
	http.RoundTripper
	started chan struct{}
	resume  chan struct{}
}

func (h heldUpload) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.Method != "PUT" {
		return h.RoundTripper.RoundTrip(r)
	}
	buf := make([]byte, 512)
	if _, err := io.ReadFull(r.Body, buf); err != nil {
		return nil, err
	}
	rest := r.Body
	defer rest.Close()
	r.Body = io.NopCloser(io.MultiReader(strings.NewReader(string(buf)), rest))
	close(h.started)
	select {
	case <-h.resume:
	case <-r.Context().Done():
		return nil, r.Context().Err()
	}
	return h.RoundTripper.RoundTrip(r)
}

func TestTasksLiveBytes(t *testing.T) {
	l := openTest(t, t.TempDir())
	dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", false)))
	importTest(t, l, newSample(t, "live.webm"))
	h := heldUpload{l.transport, make(chan struct{}), make(chan struct{})}
	l.transport = h
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { _, err := l.Tick(ctx, time.Now()); done <- err }()
	select {
	case <-h.started:
	case <-ctx.Done():
		t.Fatal("missing upload")
	}
	rows := taskList(t, l, "filter=active").Items
	if len(rows) != 1 || rows[0].Stage != "upload" || rows[0].Bytes != 512 {
		t.Fatal(rows)
	}
	changeJobs(t, l, "pause", 0, rows...)
	close(h.resume)
	must(t, <-done)
	if len(taskList(t, l, "filter=active").Items) != 0 || len(taskList(t, l, "filter=done").Items) != 1 {
		t.Fatal("stale meter")
	}
}

func TestTaskAccess(t *testing.T) {
	l := openTest(t, t.TempDir())
	h := handler(t, l)
	for _, path := range []string{"/tasks", "/api/tasks"} {
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
		if w.Code != 401 {
			t.Fatal("guest access")
		}
		for _, role := range []string{"viewer", "editor"} {
			requestAs(t, l, identity{Name: "test", Role: role}, path, "", 403)
		}
	}
	requestAs(t, l, identity{Name: "ed", Role: "editor"}, "/api/tasks", "action=retry", 403)
	requestAs(t, l, taskAdmin, "/api/tasks?page=-1", "", 400)
	requestAs(t, l, taskAdmin, "/api/tasks?filter=unknown", "", 400)
	requestAs(t, l, taskAdmin, "/api/tasks", "action=retry&items=bad", 400)
	r := httptest.NewRequest("POST", "/api/tasks", nil)
	r.SetBasicAuth("admin", password)
	r.Header.Set("Sec-Fetch-Site", "cross-site")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != 403 {
		t.Fatal("cross-site write")
	}
}

func TestTaskMigration(t *testing.T) {
	l := openTest(t, t.TempDir())
	_, err := l.db.Exec("DROP TABLE archive_pauses; PRAGMA user_version=8")
	must(t, err)
	must(t, initialize(l.db))
	var version int
	must(t, l.db.QueryRow("PRAGMA user_version").Scan(&version))
	if version != 13 {
		t.Fatal(version)
	}
}

func TestTaskPagination(t *testing.T) {
	l := openTest(t, t.TempDir())
	dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", false)))
	for i := 1; i <= 21; i++ {
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,1024,10000,320,180,'vp8','video/webm',?,NULL)", fmt.Sprintf("%064x", i), "synthetic", i)
		must(t, err)
	}
	first := taskList(t, l, "filter=local")
	second := taskList(t, l, "filter=local&page=2")
	if !first.More || second.More || len(first.Items) != 20 || len(second.Items) != 1 {
		t.Fatal("incorrect page boundaries")
	}
	duplicate := first.Items[0].Token
	requestAs(t, l, taskAdmin, "/api/tasks", "action=queue&items="+url.QueryEscape(duplicate+","+duplicate), 400)
	changeJobs(t, l, "queue", 20, first.Items...)
	if len(taskList(t, l, "filter=waiting").Items) != 20 || len(taskList(t, l, "filter=local").Items) != 1 {
		t.Fatal("batch escaped page")
	}
}
