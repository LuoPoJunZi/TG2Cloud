package main

import (
	"context"
	"net"
	"net/http"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/library"
)

func TestArchiveCommands(t *testing.T) {
	root := t.TempDir()
	call := func(args ...string) error { return run(t.Context(), append([]string{"-data", root}, args...)) }
	for _, args := range [][]string{
		{"drive", "add", "FIRST", "115", "100", "rw"},
		{"drive", "add", "DAV", "webdav", "https://example.invalid/dav/library/", "ro"},
		{"drive", "list"}, {"policy", "-at", "03:15", "-release", "-budget-mib", "512", "smart", "FIRST"},
		{"status"}, {"jobs"},
	} {
		if err := call(args...); err != nil {
			t.Fatal(args, err)
		}
	}
	t.Setenv("TG2CLOUD_MEDIA_FIRST_TOKEN", "")
	for _, args := range [][]string{
		{"drive", "remove", "FIRST"}, {"drive", "check", "FIRST"}, {"policy", "instant", "DAV"},
		{"policy", "-at", "25:00", "daily", "FIRST"}, {"policy", "smart", "FIRST"},
		{"archive", "missing"}, {"drive", "add", "FIRST", "115", "200", "rw"},
	} {
		if call(args...) == nil {
			t.Fatal("unexpected success", args)
		}
	}
	if err := call("policy", "off"); err != nil {
		t.Fatal(err)
	}
	if err := call("drive", "remove", "FIRST"); err != nil {
		t.Fatal(err)
	}
}

func TestCommands(t *testing.T) {
	root := t.TempDir()
	ctx := t.Context()
	t.Setenv("TG2CLOUD_MEDIA_PASSWORD", "")
	for _, args := range [][]string{{"serve"}, {"-data", root, "serve"}, {"-data", root, "import"}, {"-data", root, "-port", "65536", "serve"}} {
		if run(ctx, args) == nil {
			t.Fatal("invalid settings accepted")
		}
	}
	input := filepath.Join(t.TempDir(), "local.mp4")
	if err := exec.Command("ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=160x90", "-t", "1", "-c:v", "mpeg4", input).Run(); err != nil {
		t.Fatal(err)
	}
	if run(ctx, []string{"-data", root, "import", input + ".missing", input}) == nil {
		t.Fatal("partial error lost")
	}
	l, err := library.Open(root)
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	rows, err := l.List(ctx, "", 0)
	if err != nil || len(rows) != 1 {
		t.Fatal("valid file lost")
	}
	if err = run(ctx, []string{"-data", root, "import", input}); err != nil {
		t.Fatal(err)
	}
	const pass = "temporary-test-password"
	handler, err := l.Handler(pass)
	if err != nil {
		t.Fatal(err)
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	serverCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- serve(serverCtx, ln, handler) }()
	req, err := http.NewRequest("GET", "http://"+ln.Addr().String()+"/play/"+rows[0].ID, nil)
	if err != nil {
		t.Fatal(err)
	}
	req.SetBasicAuth("admin", pass)
	req.Header.Set("Range", "bytes=0-15")
	client := http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{}}
	defer client.CloseIdleConnections()
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != 206 || resp.ContentLength != 16 {
		t.Fatal("bad served range")
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(12 * time.Second):
		t.Fatal("shutdown timeout")
	}
}
