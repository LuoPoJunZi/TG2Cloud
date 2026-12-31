package library

import (
	"bytes"
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type test115 struct {
	t      *testing.T
	name   string
	data   []byte
	writes int
}

func (s *test115) RoundTrip(req *http.Request) (*http.Response, error) {
	reply := func(status int, body []byte) *http.Response {
		return &http.Response{Request: req, StatusCode: status, Header: make(http.Header), Body: io.NopCloser(bytes.NewReader(body)), ContentLength: int64(len(body))}
	}
	send := func(data any, count int) (*http.Response, error) {
		b, _ := json.Marshal(map[string]any{"state": true, "code": 0, "count": count, "data": data})
		return reply(200, b), nil
	}
	if req.URL.Host == "mock.115.com" {
		if req.Header.Get("Authorization") != "" {
			s.t.Fatal("API credential reached CDN")
		}
		if req.Header.Get("Range") == "bytes=0-0" {
			res := reply(206, s.data[:1])
			res.Header.Set("Content-Range", fmt.Sprintf("bytes 0-0/%d", len(s.data)))
			return res, nil
		}
		return reply(200, s.data), nil
	}
	if req.URL.Host != "proapi.115.com" || req.Header.Get("Authorization") != "Bearer fixture" {
		s.t.Fatal("unexpected request")
	}
	must(s.t, req.ParseForm())
	switch req.URL.Path {
	case "/open/ufile/files":
		if req.Form.Get("cid") != "241" {
			s.t.Fatal("wrong 115 folder")
		}
		if s.name == "" {
			return send([]any{}, 0)
		}
		if req.Form.Get("offset") == "0" {
			return send([]any{map[string]any{"fid": "1", "fn": "another"}}, 2)
		}
		return send([]any{map[string]any{"fid": "123", "pid": "241", "fc": "1", "fn": s.name, "fs": len(s.data), "pc": "example", "sha1": fmt.Sprintf("%X", sha1.Sum(s.data))}}, 2)
	case "/open/upload/init":
		if req.Form.Get("target") != "U_1_241" || req.Form.Get("fileid") != fmt.Sprintf("%X", sha1.Sum(s.data)) {
			s.t.Fatal("wrong upload identity")
		}
		s.name = req.Form.Get("file_name")
		s.writes++
		return send(map[string]any{"status": 2, "file_id": "123", "pick_code": "example"}, 0)
	case "/open/ufile/downurl":
		return send(map[string]any{"123": map[string]any{"url": map[string]string{"url": "https://mock.115.com/media"}}}, 0)
	}
	return nil, fmt.Errorf("unexpected operation")
}

func TestNativeArchiveAndRedirect(t *testing.T) {
	ctx := t.Context()
	l := openTest(t, t.TempDir())
	path := newSample(t, "native.webm")
	data, err := os.ReadFile(path)
	must(t, err)
	s := &test115{t: t, data: data}
	l.transport = s
	t.Setenv("TG2CLOUD_MEDIA_CLOUD_TOKEN", "fixture")
	must(t, l.AddDrive(ctx, Drive{"CLOUD", "115", "241", false}))
	must(t, l.CheckDrive(ctx, "CLOUD"))
	must(t, l.Configure(ctx, config("CLOUD", "instant", true)))
	v := importTest(t, l, path)
	step(t, l, morning, true)
	j := jobFor(t, l, v.ID)
	if j.State != "remote" || j.RemoteID != "123" || s.writes != 1 {
		t.Fatal(j)
	}
	if _, err = os.Stat(filepath.Join(l.files, v.ID)); !os.IsNotExist(err) {
		t.Fatal("copy not released")
	}
	w := get(handler(t, l), "/play/"+v.ID, "bytes=0-")
	if w.Code != 302 || w.Header().Get("Location") != "https://mock.115.com/media" || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
		t.Fatal("lost direct playback")
	}
}
