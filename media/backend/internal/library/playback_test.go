package library

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type playTransport struct {
	mode   string
	ranges []string
	t      *testing.T
}

func (p *playTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	span := r.Header.Get("Range")
	p.ranges = append(p.ranges, span)
	w := httptest.NewRecorder()
	if len(p.ranges) == 1 {
		switch p.mode {
		case "timeout":
			return nil, context.DeadlineExceeded
		case "busy":
			w.WriteHeader(503)
			return w.Result(), nil
		case "limited":
			w.WriteHeader(429)
			return w.Result(), nil
		case "denied":
			w.WriteHeader(403)
			return w.Result(), nil
		case "redirect":
			w.Header().Set("Location", "https://example.invalid")
			w.WriteHeader(302)
			return w.Result(), nil
		}
	} else if r.Header.Get("If-Match") != `"v1"` {
		p.t.Fatal("missing conditional read")
	}
	w.Header().Set("ETag", `"v1"`)
	if len(p.ranges) > 1 && p.mode == "changed" {
		w.Header().Set("ETag", `"v2"`)
	}
	http.ServeContent(w, r, "example.webm", time.Time{}, bytes.NewReader([]byte("0123456789")))
	resp := w.Result()
	if len(p.ranges) > 1 && p.mode == "missing" {
		resp.Header.Del("ETag")
	}
	if len(p.ranges) == 1 && p.mode != "busy" {
		resp.Body = io.NopCloser(io.LimitReader(resp.Body, 3))
	}
	return resp, nil
}
func TestPlaybackResume(t *testing.T) {
	l := openTest(t, t.TempDir())
	mountFixture(t, l, "NAS", []byte("0123456789"))
	path := "/play/" + mountedID(t, l, "NAS")
	for _, tc := range []struct {
		mode, span, want, requests string
		status                     int
	}{
		{"short", "bytes=2-8", "2345678", "bytes=2-8,bytes=5-8", 206},
		{"short", "", "0123456789", ",bytes=3-9", 200},
		{"busy", "bytes=2-8", "2345678", "bytes=2-8,bytes=2-8", 206},
		{"timeout", "bytes=2-8", "2345678", "bytes=2-8,bytes=2-8", 206},
		{"changed", "bytes=2-8", "234", "bytes=2-8,bytes=5-8", 206},
		{"missing", "bytes=2-8", "234", "bytes=2-8,bytes=5-8", 206},
		{"limited", "bytes=2-8", "", "bytes=2-8", 503},
		{"denied", "bytes=2-8", "", "bytes=2-8", 503},
		{"redirect", "bytes=2-8", "", "bytes=2-8", 503},
		{"invalid", "bytes=10-", "", "", 416},
		{"multiple", "bytes=0-1,3-4", "", "", 416},
	} {
		t.Run(tc.mode+tc.span, func(t *testing.T) {
			p := &playTransport{t: t, mode: tc.mode}
			l.transport = p
			w := get(handler(t, l), path, tc.span)
			if w.Code != tc.status || strings.Join(p.ranges, ",") != tc.requests || tc.status < 300 && w.Body.String() != tc.want {
				t.Fatalf("status %d requests %v body %q", w.Code, p.ranges, w.Body.String())
			}
			if tc.status < 300 && (!w.Flushed || w.Header().Get("X-Accel-Buffering") != "no") {
				t.Fatal("buffered startup")
			}
		})
	}
}
func TestPlaybackNativeChoice(t *testing.T) {
	l := openTest(t, t.TempDir())
	s := &list115{test115: &test115{t: t, data: []byte("hello")}}
	l.transport = s
	t.Setenv("TG2CLOUD_MEDIA_CLOUD_TOKEN", "fixture")
	d := Drive{"CLOUD", "115", "241", true}
	must(t, l.AddDrive(t.Context(), d))
	mountForm(t, l, d, "mount", 0, 303)
	scanOnce(t, l, true)
	id := mountedID(t, l, d.Name)
	h := handler(t, l)
	if w := get(h, "/watch/"+id, ""); w.Code != 200 || !strings.Contains(w.Body.String(), "改用中转") {
		t.Fatal("missing route")
	}
	p := "/play/" + id
	if w := get(h, p, ""); w.Code != 302 || w.Header().Get("Referrer-Policy") != "no-referrer" {
		t.Fatal("no redirect")
	}
	if w := get(h, p+"?relay=1", "bytes=0-0"); w.Code != 206 || w.Body.String() != "h" || w.Header().Get("Location") != "" {
		t.Fatal("relay", w.Code)
	}
	if w := get(h, p, "bytes=8-"); w.Code != 416 || w.Header().Get("Content-Range") != fmt.Sprintf("bytes */%d", len(s.data)) {
		t.Fatal("invalid range")
	}
}
