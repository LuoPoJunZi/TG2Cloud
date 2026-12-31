package library

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestDisallowedDestinations(t *testing.T) {
	for _, host := range []string{"claude.com", "sub.CLAUDE.ai.", "anthropic。com", "153.61.224.1", "[::ffff:160.79.104.1]", "[2607:6bc0::1]"} {
		if (Drive{Name: "DAV", Kind: "webdav", Folder: "https://" + host + "/private"}).validate() == nil {
			t.Errorf("accepted restricted host %s", host)
		}
	}
	for _, host := range []string{"notclaude.com", "claude.ai.example.org", "127.0.0.1", "153.61.223.255", "[::1]"} {
		must(t, (Drive{Name: "DAV", Kind: "webdav", Folder: "https://" + host + "/private"}).validate())
	}
}

func TestReceiptAfterChangedStage(t *testing.T) {
	l := openTest(t, t.TempDir())
	src := newSample(t, "1-video.mp4")
	info, err := os.Stat(src)
	must(t, err)
	id := strings.Repeat("d", 64)
	h := handoff{Key: strings.Repeat("e", 64), ID: id, Title: "video.mp4", Size: info.Size(), Source: "test"}
	if _, err = l.publish(t.Context(), src, id, h.Title, h.Size, &h); err == nil {
		t.Fatal("unverified content published")
	}
	var count int
	must(t, l.db.QueryRowContext(context.Background(), "SELECT count(*) FROM handoffs").Scan(&count))
	if count != 0 {
		t.Fatal("receipt persisted")
	}
	if _, err = os.Stat(filepath.Join(l.files, id)); !os.IsNotExist(err) {
		t.Fatal("invalid content left in library")
	}
}

func TestPolicyDestinations(t *testing.T) {
	policy, err := os.ReadFile("../../../../security/policy.json")
	must(t, err)
	var doc struct {
		Domains, Official, Compatibility []string
		EnableCompatibility              bool
	}
	must(t, json.Unmarshal(policy, &doc))
	if strings.Join(deniedDomains, ",") != strings.Join(doc.Domains, ",") {
		t.Fatal("domain policy drift")
	}
	agents := doc.Official
	if doc.EnableCompatibility {
		agents = append(agents, doc.Compatibility...)
	}
	for _, ua := range agents {
		if !blocked.MatchString("Mozilla/5.0 " + ua + "/1.0") {
			t.Fatal("agent policy drift")
		}
	}
	data, err := os.ReadFile("../../../../security/snapshot.json")
	must(t, err)
	var snapshot struct {
		Addresses struct{ Destinations []string }
	}
	must(t, json.Unmarshal(data, &snapshot))
	if len(snapshot.Addresses.Destinations) != len(deniedNets) {
		t.Fatal("policy length drift")
	}
	for i, prefix := range deniedNets {
		if prefix.String() != snapshot.Addresses.Destinations[i] {
			t.Fatal("destination policy drift")
		}
	}
}

func TestOrphanedDatabaseSidecar(t *testing.T) {
	root := t.TempDir()
	base := filepath.Join(root, "tg2cloud-media-v1")
	must(t, os.Mkdir(base, 0700))
	path := filepath.Join(base, "media.db-wal")
	must(t, os.WriteFile(path, []byte("incomplete"), 0600))
	if db, err := Open(root); err == nil {
		db.Close()
		t.Fatal("fresh DB created over orphaned sidecar")
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != "incomplete" {
		t.Fatal("sidecar changed")
	}
}

func TestServiceLockCrashRecovery(t *testing.T) {
	if root := os.Getenv("MEDIA_LOCK_TEST_ROOT"); root != "" {
		l := openTest(t, root)
		_, err := l.ServiceLock()
		must(t, err)
		os.Exit(17) // Deliberately skip rollback as on process termination.
	}
	root := t.TempDir()
	l := openTest(t, root)
	id := strings.Repeat("a", 64)
	_, err := l.db.Exec("INSERT INTO videos VALUES(?,'retained',1,1,1,1,'vp8','video/webm',1,NULL)", id)
	must(t, err)
	must(t, l.Close())
	for range 2 {
		cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestServiceLockCrashRecovery$")
		cmd.Env = append(os.Environ(), "MEDIA_LOCK_TEST_ROOT="+root)
		output, e := cmd.CombinedOutput()
		if e == nil || cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 17 {
			t.Fatalf("child: %v %s", e, output)
		}
		db := openTest(t, root)
		unlock, e := db.ServiceLock()
		must(t, e)
		if second, e := db.ServiceLock(); e == nil {
			second()
			t.Fatal("concurrent service accepted")
		}
		unlock()
		var title string
		must(t, db.db.QueryRow("SELECT title FROM videos WHERE id=?", id).Scan(&title))
		if title != "retained" {
			t.Fatal("library changed")
		}
		must(t, db.Close())
	}
}

type importSink struct {
	io.Writer
	syncs int
	fail  bool
}

func (s *importSink) Sync() error {
	s.syncs++
	if s.fail {
		return io.ErrClosedPipe
	}
	return nil
}

func TestImportWriteback(t *testing.T) {
	f, err := os.CreateTemp(t.TempDir(), "input")
	must(t, err)
	defer f.Close()
	must(t, f.Truncate(importSyncBytes+1))
	info, err := f.Stat()
	must(t, err)
	sink := &importSink{Writer: io.Discard, fail: true}
	id, err := copyInput(t.Context(), sink, f, info)
	pos, seekErr := f.Seek(0, io.SeekCurrent)
	must(t, seekErr)
	if err != io.ErrClosedPipe || id != "" || pos != importSyncBytes {
		t.Fatal("failed checkpoint did not stop import", pos, err)
	}
	_, err = f.Seek(0, io.SeekStart)
	must(t, err)
	sink = &importSink{Writer: io.Discard}
	id, err = copyInput(t.Context(), sink, f, info)
	must(t, err)
	if sink.syncs != 2 || !validID.MatchString(id) {
		t.Fatal("missing checkpoint or final sync")
	}
}

func TestEmptySQLiteGuard(t *testing.T) {
	for _, tc := range []struct {
		name, suffix string
		empty        bool
	}{
		{"media.db", "-journal", true}, {"service.lock.db", "-wal", true}, {"service.lock.db", "-shm", true}, {"service.lock.db", "-journal", false},
	} {
		name := filepath.Join(t.TempDir(), tc.name)
		if tc.empty {
			must(t, os.WriteFile(name, nil, 0600))
		}
		must(t, os.WriteFile(name+tc.suffix, make([]byte, 512), 0600))
		if checkSQLite(name) == nil {
			t.Fatal("invalid sidecar accepted", tc)
		}
	}
}
