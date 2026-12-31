package p115

import (
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type stub struct {
	t                   *testing.T
	data                []byte
	fault               string
	files               []map[string]any
	name                string
	puts, checks, reads int
	parts               int
}

func reply(req *http.Request, code int, body string) *http.Response {
	return &http.Response{Request: req, StatusCode: code, Status: http.StatusText(code), Header: make(http.Header), Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
}
func hash(b []byte) string { return fmt.Sprintf("%X", sha1.Sum(b)) }
func (s *stub) add() {
	id := fmt.Sprint(len(s.files) + 10)
	if s.fault == "reuse" {
		id = "10"
	}
	file := map[string]any{"fid": id, "pid": "42", "fc": "1", "fn": s.name, "fs": len(s.data), "sha1": hash(s.data), "pc": "pick" + id}
	switch s.fault {
	case "wrong-folder":
		file["pid"] = "43"
	case "wrong-size":
		file["fs"] = len(s.data) + 1
	case "wrong-id":
		file["fid"] = "123"
	case "wrong-sha":
		file["sha1"] = strings.Repeat("0", 40)
	case "duplicate":
		s.files = append(s.files, file)
	}
	s.files = append(s.files, file)
}
func (s *stub) RoundTrip(r *http.Request) (*http.Response, error) {
	t := s.t
	ok := func(v any) (*http.Response, error) {
		b, _ := json.Marshal(map[string]any{"state": true, "code": 0, "data": v, "count": len(s.files)})
		return reply(r, 200, string(b)), nil
	}
	if r.URL.Scheme != "https" {
		t.Error("expected TLS")
	}
	if r.URL.Host == "media-test.oss-cn-hangzhou.aliyuncs.com" {
		receipt := func() (*http.Response, error) {
			s.add()
			if s.fault == "bad-callback" {
				return reply(r, 200, `{"state":false}`), nil
			}
			return ok(map[string]any{"file_id": fmt.Sprint(9 + len(s.files))})
		}
		if int64(len(s.data)) > partSize {
			q := r.URL.Query()
			if r.Method == "POST" && q.Has("uploads") {
				return reply(r, 200, "<InitiateMultipartUploadResult><Bucket>media-test</Bucket><Key>fixture</Key><UploadId>test-job</UploadId></InitiateMultipartUploadResult>"), nil
			}
			if q.Get("uploadId") != "test-job" {
				t.Fatal("unexpected multipart ID")
			}
			if r.Method == "PUT" {
				start := int64(s.parts) * partSize
				s.parts++
				buf, err := io.ReadAll(r.Body)
				if err != nil || q.Get("partNumber") != fmt.Sprint(s.parts) || !bytes.Equal(buf, s.data[start:min(start+partSize, int64(len(s.data)))]) {
					t.Fatal("incorrect part data")
				}
				if s.fault == "part-403" && s.parts == 2 {
					return reply(r, 403, "<Error><Code>AccessDenied</Code></Error>"), nil
				}
				res := reply(r, 200, "")
				res.Header.Set("ETag", fmt.Sprint(s.parts))
				return res, nil
			}
			if r.Method != "POST" || s.parts != 3 || r.Header.Get("x-oss-callback") == "" {
				t.Fatal("invalid completion")
			}
			return receipt()
		}
		if r.Method != "PUT" || r.Header.Get("x-oss-callback") == "" || r.Header.Get("x-oss-security-token") != "test-session" || !strings.HasPrefix(r.Header.Get("Authorization"), "OSS ") {
			t.Error("unsigned or missing OSS callback")
		}
		body, err := io.ReadAll(r.Body)
		if err != nil || !bytes.Equal(body, s.data) {
			t.Error("incorrect OSS bytes")
		}
		s.puts++
		if s.fault == "oss-403" {
			return reply(r, 403, "<Error><Code>AccessDenied</Code></Error>"), nil
		}
		return receipt()
	}
	if r.URL.Host == "mock.115.com" {
		if r.Header.Get("Authorization") != "" || r.Header.Get("User-Agent") != agent {
			t.Error("incorrect CDN headers")
		}
		s.reads++
		start := 0
		if r.Header.Get("Range") != "bytes=0-1023" {
			start = len(s.data) - 1024
		}
		body := string(s.data[start : start+1024])
		if s.fault == "range" && start > 0 {
			body = "wrong"
		}
		res := reply(r, 206, body)
		res.Header.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, start+1023, len(s.data)))
		if s.fault == "no-range" {
			res.StatusCode = 200
		}
		return res, nil
	}
	if r.URL.Host != "proapi.115.com" || r.Header.Get("Authorization") != "Bearer test-token" {
		t.Error("unexpected API host or auth")
	}
	if err := r.ParseForm(); err != nil {
		t.Error(err)
	}
	switch r.URL.Path {
	case "/open/ufile/files":
		if s.fault == "oversize" {
			fragment := `{"state":true,"count":0,"data":[]}`
			return reply(r, 200, fragment+strings.Repeat(" ", (2<<20)-len(fragment))+"unexpected"), nil
		}
		if r.Form.Get("cid") != "42" {
			t.Error("wrong directory")
		}
		if s.fault == "expired" {
			return reply(r, 401, "test-token"), nil
		}
		if s.fault == "partial" {
			return reply(r, 200, `{"state":true,"count":101,"data":[]}`), nil
		}
		return ok(s.files)
	case "/open/upload/init":
		if r.Form.Get("target") != "U_1_42" || r.Form.Get("preid") != hash(s.data[:min(len(s.data), 128<<10)]) || r.Form.Get("fileid") != hash(s.data) {
			t.Error("wrong upload metadata")
		}
		s.name = r.Form.Get("file_name")
		if s.fault == "challenge" {
			return ok(map[string]any{"status": 7, "sign_check": "0-999999999", "sign_key": "test"})
		}
		if len(s.files) == 0 || s.fault == "no-rapid" {
			return ok(map[string]any{"status": 1, "bucket": "media-test", "object": "fixture", "callback": map[string]string{"callback": "test", "callback_var": "test"}})
		}
		if r.Form.Get("sign_key") == "" {
			return ok(map[string]any{"status": 7, "sign_check": "200-299", "sign_key": "check"})
		}
		if r.Form.Get("sign_key") != "check" || r.Form.Get("sign_val") != hash(s.data[200:300]) {
			t.Error("invalid range proof")
		}
		s.checks++
		s.add()
		return ok(map[string]any{"status": 2, "file_id": s.files[len(s.files)-1]["fid"]})
	case "/open/upload/get_token":
		return ok(map[string]string{"endpoint": "https://oss-cn-hangzhou.aliyuncs.com", "AccessKeyId": "test", "AccessKeySecret": "test-secret", "SecurityToken": "test-session"})
	case "/open/ufile/downurl":
		link := "https://mock.115.com/media?signature=private"
		if s.fault == "foreign" {
			link = "https://115.com.invalid/media"
		}
		id := strings.TrimPrefix(r.Form.Get("pick_code"), "pick")
		return ok(map[string]any{id: map[string]any{"url": map[string]string{"url": link}}})
	default:
		t.Fatal("unexpected request")
	}
	return nil, nil
}

func TestArchive(t *testing.T) {
	for _, fault := range []string{"success", "expired", "partial", "challenge", "oss-403", "wrong-folder", "wrong-size", "wrong-sha", "wrong-id", "bad-callback", "duplicate", "range", "no-range", "reuse", "foreign", "no-rapid"} {
		t.Run("case-"+fault, func(t *testing.T) {
			data := bytes.Repeat([]byte("media-test-data"), 12000)
			s := &stub{t: t, data: data, files: []map[string]any{}, fault: fault}
			path := filepath.Join(t.TempDir(), "sample.webm")
			if err := os.WriteFile(path, data, 0600); err != nil {
				t.Fatal(err)
			}
			d := drive{"test-token", "42", client(s)}
			var out bytes.Buffer
			err := d.probe(context.Background(), path, "test", true, &out)
			if fault == "success" || fault == "no-rapid" {
				if err != nil {
					t.Fatal(err)
				}
				if s.reads != 4 || len(s.files) != 2 {
					t.Fatal("incomplete validation")
				}
				if fault == "success" && (s.puts != 1 || s.checks != 1 || !strings.Contains(out.String(), "round=2 rapid=true")) {
					t.Fatal("rapid path missed")
				}
				if fault == "no-rapid" && (s.puts != 2 || strings.Contains(out.String(), "rapid=true")) {
					t.Fatal("false rapid success")
				}
				if _, err = os.Stat(path); !os.IsNotExist(err) {
					t.Fatal("not cleaned")
				}
			} else {
				if err == nil {
					t.Fatal("fault accepted")
				}
				if strings.Contains(err.Error(), "test-token") || strings.Contains(err.Error(), "private") {
					t.Fatal("sensitive error")
				}
				if b, err := os.ReadFile(path); err != nil || !bytes.Equal(b, data) {
					t.Fatal("lost local file")
				}
				t.Log(err)
			}
		})
	}
}
func TestMultipart(t *testing.T) {
	for _, fault := range []string{"success", "part-403"} {
		t.Run(fault, func(t *testing.T) {
			data := make([]byte, 2*partSize+1234)
			data[0] = 1
			data[partSize] = 2
			data[2*partSize] = 3
			path := filepath.Join(t.TempDir(), "parts.mp4")
			if err := os.WriteFile(path, data, 0600); err != nil {
				t.Fatal(err)
			}
			s := &stub{t: t, data: data, files: []map[string]any{}, fault: fault}
			d := drive{"test-token", "42", client(s)}
			err := d.probe(context.Background(), path, "parts", true, io.Discard)
			if fault == "success" {
				if err != nil || s.parts != 3 || s.checks != 1 {
					t.Fatalf("multipart failed: %v", err)
				}
			} else if err == nil || s.parts != 2 || len(s.files) != 0 {
				t.Fatal("failed part accepted")
			} else if _, err := os.Stat(path); err != nil {
				t.Fatal("local copy lost")
			}
		})
	}
}

func TestOnlyPrivateCopyEligible(t *testing.T) {
	for _, tc := range []struct {
		name, fault string
		clean       bool
		remaining   int
	}{
		{"default", "", false, 1}, {"explicit", "", true, 0}, {"uncertain", "bad-callback", true, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			root := t.TempDir()
			input := filepath.Join(t.TempDir(), "input.webm")
			data := bytes.Repeat([]byte("synthetic"), 512)
			if err := os.WriteFile(input, data, 0600); err != nil {
				t.Fatal(err)
			}
			d := drive{"test-token", "42", client(&stub{t: t, data: data, files: []map[string]any{}, fault: tc.fault})}
			err := d.fixture(context.Background(), input, root, tc.clean, io.Discard)
			if (err != nil) != (tc.fault != "") {
				t.Fatalf("unexpected result: %v", err)
			}
			files, err := filepath.Glob(filepath.Join(root, "*", "sample.webm"))
			if err != nil || len(files) != tc.remaining {
				t.Fatal("unexpected private copy count")
			}
			for _, path := range append(files, input) {
				if b, err := os.ReadFile(path); err != nil || !bytes.Equal(b, data) {
					t.Fatal("source or retained file damaged")
				}
			}
		})
	}
}

func TestCleanupChanged(t *testing.T) {
	path := filepath.Join(t.TempDir(), "sample.mp4")
	if err := os.WriteFile(path, []byte("first"), 0600); err != nil {
		t.Fatal(err)
	}
	orig, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Rename(path, path+".old"); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(path, []byte("other"), 0600); err != nil {
		t.Fatal(err)
	}
	if cleanup(path, orig, hash([]byte("first"))) == nil {
		t.Fatal("replaced file removed")
	}
	if b, err := os.ReadFile(path); err != nil || string(b) != "other" {
		t.Fatal("replacement changed")
	}
}
func TestPlayback(t *testing.T) {
	d := drive{"test-token", "42", client(&stub{t: t})}
	handler := d.playback(object{ID: "10", Pick: "pick10"}, "/play/test")
	for path, expected := range map[string]int{"/play/test": 302, "/play/other": 404} {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
		if w.Code != expected || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
			t.Fatalf("playback %d", w.Code)
		}
	}
}
