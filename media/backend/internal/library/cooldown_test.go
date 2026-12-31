package library

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

func TestArchiveCooldownPerTarget(t *testing.T) {
	for _, tc := range []struct {
		reason string
		delay  time.Duration
	}{
		{"authorization", time.Hour}, {"limited", 5 * time.Minute},
	} {
		t.Run(tc.reason, func(t *testing.T) {
			ctx := t.Context()
			root := t.TempDir()
			lib := openTest(t, root)
			remote := dav(t, lib)
			if tc.reason == "authorization" {
				t.Setenv("TG2CLOUD_MEDIA_FIRST_PASSWORD", "expired")
			} else {
				remote.set("limited")
			}
			var ids []string
			for i, target := range []string{"FIRST", "FIRST", "SECOND"} {
				must(t, lib.Configure(ctx, config(target, "instant", true)))
				data := bytes.Repeat([]byte{byte(i)}, 2048)
				id := fmt.Sprintf("%x", sha256.Sum256(data))
				ids = append(ids, id)
				must(t, os.WriteFile(filepath.Join(lib.files, id), data, 0600))
				_, err := lib.db.Exec("INSERT INTO videos VALUES(?,?,2048,1,1,1,'vp8','video/webm',1,NULL)", id, "test.webm")
				must(t, err)
				must(t, lib.Queue(ctx, id))
			}
			if _, err := lib.Tick(ctx, morning); err == nil {
				t.Fatal("failed drive accepted")
			}
			first := jobFor(t, lib, ids[0])
			if first.Error != tc.reason || first.Due != morning.Add(tc.delay).Unix() {
				t.Fatal(first)
			}
			must(t, lib.Close())
			lib = openTest(t, root)
			step(t, lib, morning.Add(time.Second), true)
			if jobFor(t, lib, ids[1]).Attempts != 0 || jobFor(t, lib, ids[2]).State != "remote" {
				t.Fatal("wrong drive delayed")
			}
			step(t, lib, morning.Add(tc.delay-time.Second), false)
			for _, id := range ids[:2] {
				must(t, verifyExisting(filepath.Join(lib.files, id), id, 2048))
			}
			remote.set("")
			t.Setenv("TG2CLOUD_MEDIA_FIRST_PASSWORD", password)
			step(t, lib, morning.Add(tc.delay), true)
			step(t, lib, morning.Add(tc.delay+time.Second), true)
			if remote.writes() != 3 {
				t.Fatal("missing or duplicate transfers")
			}
		})
	}
}

func TestNativeHTTPClassification(t *testing.T) {
	for code, want := range map[int]error{401: errAuth, 403: errAuth, 429: errLimited} {
		if got := classifyHTTP(fmt.Errorf("115: %w", p115.ResponseError(code))); !errors.Is(got, want) {
			t.Fatal(code, got)
		}
	}
}
