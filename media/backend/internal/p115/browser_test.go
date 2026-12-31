//go:build browser

package p115

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

// Two real loopback origins exercise redirect and seek without a cloud account.
func TestBrowser(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Second)
	defer cancel()
	d := drive{"test-token", "42", client(&stub{t: t})}
	path := filepath.Join(t.TempDir(), "clip.webm")
	// A headless canvas recorder can produce an empty WebM. Use the same
	// deterministic video generator as the local and archived player tests.
	generate := exec.CommandContext(ctx, "ffmpeg", "-nostdin", "-v", "error",
		"-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24", "-t", "3",
		"-threads", "1", "-c:v", "libvpx", path)
	if output, err := generate.CombinedOutput(); err != nil {
		t.Fatalf("generate WebM: %v %s", err, output)
	}
	cdn := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "" || r.URL.Path != "/clip.webm" {
			w.WriteHeader(403)
			return
		}
		w.Header().Set("Content-Type", "video/webm")
		http.ServeFile(w, r, path)
	}))
	defer cdn.Close()
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{$}", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = w.Write([]byte("<!doctype html><title>Media playback test</title><body></body>"))
	})
	mux.Handle("/play/test", redirectHandler("/play/test", func(*http.Request) (string, error) { return cdn.URL + "/clip.webm", nil }))
	server := httptest.NewServer(mux)
	defer server.Close()
	cmd := exec.CommandContext(ctx, "node", "../../testdata/play.cjs", server.URL)
	cmd.Env = []string{}
	for _, key := range []string{"PATH", "NODE_PATH", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA", "TEMP", "TMP", "HOME", "LANG", "ProgramFiles", "ProgramFiles(x86)"} {
		if v, ok := os.LookupEnv(key); ok {
			cmd.Env = append(cmd.Env, key+"="+v)
		}
	}
	out, err := cmd.CombinedOutput()
	t.Log(string(out))
	if err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil || len(data) < 2048 {
		t.Fatal("missing test video")
	}
	s := &stub{t: t, data: data, files: []map[string]any{}}
	d.client = client(s)
	if err := d.probe(ctx, path, "browser", true, os.Stdout); err != nil {
		t.Fatal(err)
	}
	if s.puts != 1 || s.checks != 1 || s.reads != 4 {
		t.Fatal("expected one upload and one rapid transfer")
	}
	if _, err = os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("test clip was not removed")
	}
}
