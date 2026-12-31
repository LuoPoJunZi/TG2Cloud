package library

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestBudgetForLargeInput(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	dav(t, l)
	input := newSample(t, "video.webm")
	info, err := os.Stat(input)
	must(t, err)
	p := config("FIRST", "smart", true)
	p.Budget = info.Size()*2 - 1
	must(t, l.Configure(ctx, p))
	v := importTest(t, l, input)
	step(t, l, morning, false)
	if _, err = l.Import(ctx, input); !errors.Is(err, errBudget) {
		t.Fatal("expected budget refusal")
	}
	if jobFor(t, l, v.ID).State != "queued" {
		t.Fatal("no early release")
	}
	step(t, l, morning, true)
	if _, err = os.Stat(input); err != nil {
		t.Fatal("input lost")
	}
	if importTest(t, l, input).ID != v.ID {
		t.Fatal("lost identity")
	}
}

func TestWorkerCleanupMismatch(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	d := dav(t, l)
	must(t, l.Configure(ctx, config("FIRST", "instant", true)))
	v := importTest(t, l, newSample(t, "source.webm"))
	g := l.gate(v.ID)
	g.RLock()
	step(t, l, morning, true)
	g.RUnlock()
	changed := bytes.Repeat([]byte("x"), int(v.Size))
	path := filepath.Join(l.files, v.ID)
	must(t, os.WriteFile(path, changed, 0600))
	if _, err := l.Tick(ctx, morning.Add(time.Hour)); err == nil {
		t.Fatal("unexpected success")
	}
	if got, err := os.ReadFile(path); err != nil || !bytes.Equal(got, changed) {
		t.Fatal("removed changed local file")
	}
	if d.writes() != 1 || jobFor(t, l, v.ID).Error != "local" {
		t.Fatal("wrong error category")
	}
}

func TestWorkerAfterUnlink(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	d := dav(t, l)
	must(t, l.Configure(ctx, config("FIRST", "instant", true)))
	v := importTest(t, l, newSample(t, "source.webm"))
	step(t, l, morning, true)
	_, err := l.db.Exec("UPDATE archives SET state='cleanup' WHERE video=?", v.ID)
	must(t, err)
	step(t, l, morning.Add(time.Hour), true)
	if d.writes() != 1 || jobFor(t, l, v.ID).State != "remote" {
		t.Fatal("failed recovery after unlink")
	}
}
