package library

import (
	"encoding/json"
	"fmt"
	"net/url"
	"strings"
	"testing"
	"time"
)

func TestWebPlanGuards(t *testing.T) {
	l := openTest(t, t.TempDir())
	s := sampleBot()
	s.Controls = 1
	key := strings.Repeat("f", 64)
	s.Plans = []pendingPlan{{ID: 12, Revision: 3, Stamp: key, Expires: time.Now().Unix() + 60, Listener: true, Title: "<sample>"}}
	b := &l.panel
	b.paired = true
	b.latest = s
	form := url.Values{"id": {"12"}, "revision": {"3"}, "epoch": {s.Epoch}, "stamp": {key}, "action": {"approve"}}
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 409)
	form.Set("confirm", "yes")
	for _, role := range []string{"viewer", "editor"} {
		user := identity{Name: "member", Role: role}
		requestAs(t, l, user, "/telegram", "", 403)
		requestAs(t, l, user, "/telegram", form.Encode(), 403)
	}
	page := requestAs(t, l, taskAdmin, "/telegram", "", 200)
	if strings.Contains(page, "<sample>") || !strings.Contains(page, "&lt;sample&gt;") {
		t.Fatal("unsafe title")
	}
	b.latest.Cooldown = 9
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 409)
	b.latest.Cooldown = 0
	b.latest.Plans[0].Expires = 1
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 409)
	b.latest.Plans[0].Expires = time.Now().Unix() + 60
	form.Set("revision", "4")
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 409)
	form.Set("revision", "3")
	b.latest.Logged = false
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 409)
	b.latest.Plans[0].Listener = false
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 303)
	requestAs(t, l, taskAdmin, "/telegram", form.Encode(), 409)
}
func TestBotArchiveScopeAndReplay(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	dav(t, l)
	must(t, l.Configure(ctx, config("FIRST", "daily", true)))
	id := strings.Repeat("a", 64)
	key := strings.Repeat("b", 64)
	_, err := l.db.Exec("INSERT INTO videos VALUES(?,'sample',10,0,0,0,'','video/webm',0,NULL)", id)
	must(t, err)
	_, err = l.db.Exec("INSERT INTO handoffs VALUES(?,?,'source','','sample')", key, id)
	must(t, err)
	must(t, l.Queue(ctx, id))
	request := archiveRequest{Time: time.Now().Unix(), Receipts: []botReceipt{{key, id}}}
	send := func(n int, fail bool) archiveReply {
		t.Helper()
		data, e := json.Marshal(request)
		must(t, e)
		r, e := l.botArchive(ctx, fmt.Sprintf("%064x", n), data)
		if (e != nil) != fail {
			t.Fatalf("unexpected error: %v", e)
		}
		return r
	}
	item := send(1, false).Items[0]
	if item.Action != "pause" {
		t.Fatal(item.State)
	}
	send(1, true)
	request.Action = "pause"
	request.Stamp = item.Stamp
	request.Receipts[0].Key = strings.Repeat("c", 64)
	if send(2, false).Changed {
		t.Fatal("foreign receipt")
	}
	request.Receipts[0].Key = key
	request.Time -= 60
	send(3, true)
	request.Time += 60
	request.Stamp = "invalid"
	if send(4, false).Changed {
		t.Fatal("invalid stamp")
	}
	request.Stamp = item.Stamp
	l.active[0] = id
	if send(5, false).Changed {
		t.Fatal("active task changed")
	}
	l.active[0] = ""
	if !send(6, false).Changed || send(7, false).Changed {
		t.Fatal("pause replay")
	}
	request.Action = ""
	current := send(8, false).Items[0]
	if current.Action != "resume" || current.State != "paused" {
		t.Fatal("missing resume")
	}
	request.Action = "resume"
	request.Stamp = current.Stamp
	if !send(9, false).Changed {
		t.Fatal("resume failed")
	}
	_, err = l.db.Exec("UPDATE archives SET error='limited',due=unixepoch()+900")
	must(t, err)
	request.Action = ""
	if send(10, false).Items[0].Action != "" {
		t.Fatal("cooldown bypassed")
	}
	_, err = l.db.Exec("UPDATE archives SET error='transfer',due=unixepoch()+90")
	must(t, err)
	current = send(11, false).Items[0]
	request.Action = "retry"
	request.Stamp = current.Stamp
	if !send(12, false).Changed || send(13, false).Changed {
		t.Fatal("retry replay")
	}
}
