package p115

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
)

// File-backed fixture substitutes only the encrypted SQLite adapter. The
// production HTTP client, SDK, ticket decoding and part planner run unchanged.
type fileState string

type openResume struct{ *stub }

func (s openResume) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Path == "/open/upload/init" || r.URL.Query().Has("uploads") {
		s.t.Fatal("restarted existing upload")
	}
	if r.Method == "GET" && r.URL.Query().Get("uploadId") == "test-job" {
		return reply(r, 200, "<ListPartsResult><Bucket>media-test</Bucket><Key>fixture</Key><UploadId>test-job</UploadId><Part><PartNumber>1</PartNumber><ETag>first</ETag><Size>8388608</Size></Part></ListPartsResult>"), nil
	}
	return s.stub.RoundTrip(r)
}

func TestOpenArchiveResume(t *testing.T) {
	root := t.TempDir()
	s := openResume{&stub{t: t, parts: 1, data: bytes.Repeat([]byte{17}, int(2*partSize)+17), name: "fixture.mp4"}}
	s.files = []map[string]any{}
	f, e := os.Create(filepath.Join(root, "input"))
	if e != nil {
		t.Fatal(e)
	}
	defer f.Close()
	if _, e = f.Write(s.data); e != nil {
		t.Fatal(e)
	}
	a, e := NewArchive("42", "test-token", s)
	if e != nil {
		t.Fatal(e)
	}
	state := fileState(filepath.Join(root, "state"))
	raw, e := json.Marshal(checkpoint{ticket{Status: 1, Bucket: "media-test", Object: "fixture", Callback: json.RawMessage(`{"callback":"test","callback_var":"test"}`)}, "test-job"})
	if e != nil {
		t.Fatal(e)
	}
	if e = state.Save(t.Context(), raw); e != nil {
		t.Fatal(e)
	}
	id, e := a.Put(WithResume(t.Context(), state), s.name, f, int64(len(s.data)), hash(s.data))
	if e != nil || id != "10" || s.parts != 3 || len(s.files) != 1 {
		t.Fatal("open platform resume", e, s.parts)
	}
}

func (f fileState) Load(context.Context) ([]byte, error) {
	b, e := os.ReadFile(string(f))
	if os.IsNotExist(e) {
		return nil, nil
	}
	return b, e
}
func (f fileState) Save(_ context.Context, b []byte) error {
	if b == nil {
		return os.Remove(string(f))
	}
	return os.WriteFile(string(f), b, 0600)
}

type resumeFixture struct {
	*archiveService
	phase   string
	numbers []string
	lists   int
}

func (s *resumeFixture) RoundTrip(r *http.Request) (*http.Response, error) {
	q := r.URL.Query()
	if q.Get("uploadId") == "job" && r.Method == "GET" {
		s.lists++
		if s.phase == "expired" {
			return reply(r, 404, "<Error><Code>NoSuchUpload</Code></Error>"), nil
		}
		if s.phase == "limited" {
			return reply(r, 429, "<Error><Code>TooManyRequests</Code></Error>"), nil
		}
		n, sz, job, more := 1, partSize, "job", false
		switch s.phase {
		case "gap":
			n = 2
		case "short":
			sz--
		case "foreign":
			job = "other"
		case "pages":
			if s.lists == 1 {
				more = true
			} else if q.Get("part-number-marker") == "1" {
				n = 2
			} else {
				s.t.Fatal("bad marker")
			}
		}
		return reply(r, 200, fmt.Sprintf("<ListPartsResult><Bucket>media-test</Bucket><Key>fixture</Key><UploadId>%s</UploadId><IsTruncated>%t</IsTruncated><NextPartNumberMarker>%d</NextPartNumberMarker><Part><PartNumber>%d</PartNumber><ETag>etag</ETag><Size>%d</Size></Part></ListPartsResult>", job, more, n, n, sz)), nil
	}
	if n := q.Get("partNumber"); n != "" {
		s.numbers = append(s.numbers, n)
		if n == "2" && s.phase == "crash" && s.parts == 1 {
			os.Exit(19)
		}
	}
	return s.archiveService.RoundTrip(r)
}

func TestMultipartProcessRestart(t *testing.T) {
	root := os.Getenv("MEDIA_PART_PROCESS_FIXTURE")
	child := root != ""
	if !child {
		root = t.TempDir()
		cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestMultipartProcessRestart$")
		cmd.Env = append(os.Environ(), "MEDIA_PART_PROCESS_FIXTURE="+root)
		out, e := cmd.CombinedOutput()
		if e == nil || cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 19 {
			t.Fatalf("child %v %s", e, out)
		}
	}
	state := fileState(filepath.Join(root, "fixture-state"))
	data := bytes.Repeat([]byte{42}, int(2*partSize)+123)
	path := filepath.Join(root, "fixture.mp4")
	if child {
		if e := os.WriteFile(path, data, 0600); e != nil {
			t.Fatal(e)
		}
	}
	f, e := os.Open(path)
	if e != nil {
		t.Fatal(e)
	}
	defer f.Close()
	modes := []string{"gap", "short", "foreign", "limited", "resume", "pages", "expired"}
	if child {
		modes = []string{"crash"}
	}
	for _, mode := range modes {
		s := &resumeFixture{archiveService: &archiveService{t: t, data: data}, phase: mode}
		a, e := NewWebArchive("42", "12", "UID=private", s, nil)
		if e != nil {
			t.Fatal(e)
		}
		a.codec = s.archiveService
		var tr meter.Tracker
		ctx := WithResume(meter.Track(t.Context(), &tr), state)
		meter.Begin(ctx, "upload")
		id, e := a.Put(ctx, "fixture.mp4", f, int64(len(data)), hash(data))
		if child {
			t.Fatal("did not reach second part", e)
		}
		if s.inits != 0 || s.aborts != 0 || s.lists == 0 {
			t.Fatal(mode, "session restarted", s.inits, s.lists, s.aborts, e)
		}
		_, sent, _, _, offset := tr.Progress(time.Now())
		switch mode {
		case "resume", "pages":
			want, skip := "[2 3]", partSize
			if mode == "pages" {
				want, skip = "[3]", 2*partSize
			}
			if e != nil || id != "98" || s.commits != 1 || fmt.Sprint(s.numbers) != want || offset != skip || sent != int64(len(data)) {
				t.Fatal(mode, e, s.numbers, offset, sent)
			}
		default:
			if e == nil || s.parts != 0 || s.commits != 0 {
				t.Fatal("unsafe continuation", mode)
			}
			if mode == "limited" && !errors.Is(e, ResponseError(429)) {
				t.Fatal("lost rate limit", e)
			}
			raw, err := state.Load(ctx)
			if err != nil || (mode == "expired") != (raw == nil) {
				t.Fatal("wrong expiry", mode, e)
			}
		}
	}
}
