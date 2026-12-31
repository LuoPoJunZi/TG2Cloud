package library

import (
	"bytes"
	"errors"
	"strings"
	"testing"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

func TestEncryptedResumeMigrationAndCleanup(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	id := strings.Repeat("b", 64)
	_, err := l.db.Exec("DROP TRIGGER release_session; DROP TABLE upload_sessions; PRAGMA user_version=12")
	must(t, err)
	_, err = l.db.Exec("INSERT INTO drives VALUES('SG','115web','42',0);")
	must(t, err)
	_, err = l.db.Exec("INSERT INTO videos VALUES(?,'fixture',20000000,1,1,1,'vp8','video/webm',1,NULL)", id)
	must(t, err)
	_, err = l.db.Exec("INSERT INTO archives(video,target,name,state,release) VALUES(?,'SG','fixture.webm','verify',1)", id)
	must(t, err)
	_, err = l.db.Exec("INSERT INTO archive_pauses VALUES(?)", id)
	must(t, err)
	must(t, l.Close())
	l = openTest(t, root)
	_, err = l.box(true)
	must(t, err)
	j := jobFor(t, l, id)
	binding := func(job Job, account string) p115.ResumeStore {
		return l.resumeFor(job, account)
	}
	data := []byte("synthetic-session-do-not-log")
	must(t, binding(j, "web115:12").Save(ctx, data))
	var raw []byte
	must(t, l.db.QueryRow("SELECT sealed FROM upload_sessions").Scan(&raw))
	if bytes.Contains(raw, data) {
		t.Fatal("plaintext session")
	}
	must(t, l.Close())
	l = openTest(t, root)
	if got, e := binding(j, "web115:12").Load(ctx); e != nil || !bytes.Equal(got, data) {
		t.Fatal("lost session", e)
	}
	if _, e := binding(j, "web115:13").Load(ctx); !errors.Is(e, errConflict) {
		t.Fatal("account changed")
	}
	other := j
	other.Folder = "77"
	if _, e := binding(other, "web115:12").Load(ctx); !errors.Is(e, errConflict) {
		t.Fatal("target changed")
	}
	var paused int
	must(t, l.db.QueryRow("SELECT count(*) FROM archive_pauses WHERE video=?", id).Scan(&paused))
	if paused != 1 {
		t.Fatal("pause lost")
	}
	_, err = l.db.Exec("UPDATE archives SET verified=123,state='kept' WHERE video=?", id)
	must(t, err)
	if got, e := binding(j, "web115:12").Load(ctx); e != nil || got != nil {
		t.Fatal("stale session")
	}
}
