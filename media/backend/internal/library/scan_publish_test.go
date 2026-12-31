package library

import (
	"context"
	"fmt"
	"testing"
)

func scanFixture(tb testing.TB, n int) (*Library, scanTarget, []scanned) {
	tb.Helper()
	l, err := Open(tb.TempDir())
	if err != nil {
		tb.Fatal(err)
	}
	tb.Cleanup(func() { l.Close() })
	target := scanTarget{Drive: Drive{"CLOUD", "115", "241", true}, key: "fixture", revision: 1}
	if err = l.AddDrive(context.Background(), target.Drive); err != nil {
		tb.Fatal(err)
	}
	if _, err = l.db.Exec("INSERT INTO mounts(target,key,state) VALUES('CLOUD','fixture','scanning')"); err != nil {
		tb.Fatal(err)
	}
	items := make([]scanned, n)
	for i := range items {
		items[i] = scanned{entry: entry{name: fmt.Sprintf("%d.mp4", i), id: fmt.Sprint(i + 1), size: 10}, mime: "video/mp4", category: "CLOUD"}
	}
	if err = l.publishScan(context.Background(), target, items, 1); err != nil {
		tb.Fatal(err)
	}
	return l, target, items
}

func TestScanDelta(t *testing.T) {
	l, target, items := scanFixture(t, 100)
	publish := func(rows []scanned) error {
		_, e := l.db.Exec("UPDATE mounts SET state='scanning'")
		must(t, e)
		return l.publishScan(t.Context(), target, rows, 2)
	}
	changes := func() int {
		var n int
		must(t, l.db.QueryRow("SELECT total_changes()").Scan(&n))
		return n
	}
	before := changes()
	must(t, publish(items))
	if n := changes() - before; n != 2 {
		t.Errorf("unchanged snapshot wrote %d rows, expected two state transitions", n)
	}
	items[0].name = "new.mp4"
	items[0].folder = "new/"
	items[0].parents = "55/"
	items[0].category = "new"
	must(t, publish(items[:99]))
	check := func(expected int) {
		var n int
		must(t, l.db.QueryRow("SELECT count(*) FROM indexed_media WHERE present=1").Scan(&n))
		if n != expected {
			t.Fatalf("visible %d", n)
		}
		var title string
		must(t, l.db.QueryRow("SELECT title FROM videos JOIN indexed_media ON id=video WHERE path='new/' AND parents='55/' AND category='new'").Scan(&title))
		if title != "new.mp4" {
			t.Fatal(title)
		}
	}
	check(99)
	if publish([]scanned{items[1], items[1]}) == nil {
		t.Error("duplicate identity published")
	}
	check(99)
	must(t, publish(items))
	check(100)
}

func BenchmarkUnchangedScan(b *testing.B) {
	l, target, items := scanFixture(b, 1000)
	ctx := b.Context()
	b.ReportAllocs()
	for b.Loop() {
		if _, err := l.db.Exec("UPDATE mounts SET state='scanning'"); err != nil {
			b.Fatal(err)
		}
		if err := l.publishScan(ctx, target, items, 2); err != nil {
			b.Fatal(err)
		}
	}
}
