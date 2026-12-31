package p115

import "testing"

func TestMountedCookieList(t *testing.T) {
	s := &archiveService{t: t, visible: true, data: []byte("fixture")}
	a, e := NewWebArchive("42", "12", "UID=private", s, nil)
	if e != nil {
		t.Fatal(e)
	}
	var entries []Entry
	visit := func(item Entry) error { entries = append(entries, item); return nil }
	if e = a.List(t.Context(), visit); e != nil || len(entries) != 1 || entries[0] != (Entry{"98", "fixture.mp4", 7, false}) {
		t.Fatalf("list %v %v", entries, e)
	}
	s.mode = "stale"
	if a.List(t.Context(), visit) == nil {
		t.Fatal("partial page accepted")
	}
}
