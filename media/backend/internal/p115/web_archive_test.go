package p115

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
)

type archiveService struct {
	t                                     *testing.T
	mode                                  string
	data                                  []byte
	visible                               bool
	inits, tokens, commits, parts, aborts int
}

func (s *archiveService) init(ctx context.Context, a *WebArchive, v url.Values, version string) ([]byte, error) {
	s.inits++
	if v.Get("fileid") != hash(s.data) || v.Get("target") != "U_1_42" || v.Get("filename") != "fixture.mp4" || v.Get("userid") != "12" || v.Get("sig") == "" || v.Get("token") == "" || version != "38.1.2.0" {
		s.t.Fatal("invalid request")
	}
	switch s.mode {
	case "rotated", "partial", "wrong-id", "large-rotated":
		return []byte(`{"status":1,"pickcode":"provisional","bucket":"media-test","object":"fixture","callback":{"callback":"ok","callback_var":"var"}}`), nil
	case "range":
		return []byte(`{"status":7,"statuscode":701,"sign_key":"test","sign_check":"1-999999"}`), nil
	case "rapid":
		if s.inits == 1 {
			return []byte(`{"status":7,"statuscode":701,"sign_key":"test","sign_check":"1-3"}`), nil
		}
		if v.Get("sign_val") != hash(s.data[1:4]) || v.Get("sign_key") != "test" {
			s.t.Fatal("incorrect range")
		}
		s.visible = true
		return []byte(`{"status":2,"pickcode":"pick"}`), nil
	}
	return []byte(`{"status":1,"bucket":"media-test","object":"fixture","callback":{"callback":"ok","callback_var":"var"}}`), nil
}
func (s *archiveService) link(_ context.Context, _ *WebArchive, pick, ua string) ([]byte, []*http.Cookie, error) {
	if pick != "pick" || ua != "unit" {
		s.t.Fatal("link metadata")
	}
	host := "test.115cdn.com"
	if s.mode == "net" {
		host = "test.115cdn.net"
	}
	if s.mode == "lookalike" {
		host = "test.115cdn.net.invalid"
	}
	if s.mode == "foreign" {
		host = "test.invalid"
	}
	return []byte(fmt.Sprintf(`{"98":{"file_name":"fixture.mp4","file_size":%d,"pick_code":"pick","url":{"url":"https://%s/body"}}}`, len(s.data), host)), []*http.Cookie{{Name: "UID", Value: "private"}, {Name: "delivery", Value: "ok"}}, nil
}
func (s *archiveService) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Scheme != "https" {
		s.t.Fatal("insecure transport")
	}
	q := r.URL.Query()
	ok := func(b string) (*http.Response, error) { return reply(r, 200, b), nil }
	switch r.URL.Host {
	case "test.115cdn.net.invalid", "test.invalid":
		s.t.Fatal("request reached an untrusted download host")
	case "test.115cdn.net":
		if r.Header.Get("Cookie") != "" || r.Header.Get("Authorization") != "" {
			s.t.Fatal("credentials sent to new CDN")
		}
		return ok(string(s.data))
	case "appversion.115.com":
		if r.Header.Get("Cookie") != "" {
			s.t.Fatal("cookie on version check")
		}
		return ok(`{"data":{"win":{"version_code":"38.1.2.0"}}}`)
	case "test.115cdn.com":
		if s.mode == "timeout" {
			<-r.Context().Done()
			return nil, r.Context().Err()
		}
		if r.Header.Get("Cookie") != "delivery=ok" || r.Header.Get("Authorization") != "" {
			s.t.Fatal("leak to download host")
		}
		return ok(string(s.data))
	case "media-test.oss-cn-shenzhen.aliyuncs.com":
		if r.Header.Get("Cookie") != "" || r.Header.Get("x-oss-security-token") == "" || !strings.HasPrefix(r.Header.Get("Authorization"), "OSS ") {
			s.t.Fatal("invalid OSS headers")
		}
		if q.Has("uploads") {
			return ok("<InitiateMultipartUploadResult><Bucket>media-test</Bucket><Key>fixture</Key><UploadId>job</UploadId></InitiateMultipartUploadResult>")
		}
		if r.Method == "DELETE" {
			s.aborts++
			return reply(r, 204, ""), nil
		}
		if len(s.data) > int(p115MultipartThreshold) && q.Get("uploadId") != "job" {
			s.t.Fatal("wrong upload")
		}
		if r.Method == "PUT" {
			body, e := io.ReadAll(r.Body)
			if e != nil {
				s.t.Fatal(e)
			}
			if q.Has("partNumber") {
				n, _ := strconv.Atoi(q.Get("partNumber"))
				lo := (n - 1) * int(partSize)
				if !bytes.Equal(s.data[lo:min(lo+int(partSize), len(s.data))], body) {
					s.t.Fatal("part content")
				}
				s.parts++
				if s.mode == "interrupted" && s.parts >= 2 && s.parts <= 4 {
					if n != 2 {
						s.t.Fatal("expected retry of the second part only")
					}
					return reply(r, 503, "<Error><Code>ServiceUnavailable</Code></Error>"), nil
				}
				if s.mode == "throttled" {
					return reply(r, 429, "<Error><Code>TooManyRequests</Code></Error>"), nil
				}
				if s.mode == "refresh" && s.parts == 1 {
					return reply(r, 403, "<Error><Code>SecurityTokenExpired</Code></Error>"), nil
				}
				if s.mode == "abort" {
					return reply(r, 403, "<Error><Code>AccessDenied</Code></Error>"), nil
				}
				res := reply(r, 200, "")
				res.Header.Set("ETag", fmt.Sprint(n))
				return res, nil
			}
			if !bytes.Equal(s.data, body) {
				s.t.Fatal("single put")
			}
		}
		if r.Header.Get("x-oss-callback") == "" {
			s.t.Fatal("missing callback")
		}
		s.commits++
		s.visible = true
		switch s.mode {
		case "rotated", "large-rotated", "wrong-id":
			id := "98"
			if s.mode == "wrong-id" {
				id = "99"
			}
			return ok(fmt.Sprintf(`{"state":true,"data":{"file_id":%q,"cid":"42","pick_code":"pick","file_name":"fixture.mp4","file_size":%d,"sha1":"%s"}}`, id, len(s.data), hash(s.data)))
		}
		if s.mode == "lost" {
			return ok("truncated")
		}
		if s.mode == "wrong" {
			return ok(`{"state":true,"data":{"file_id":"98","cid":"7"}}`)
		}
		return ok(`{"state":true,"data":{"file_id":"98","cid":"42","pick_code":"pick"}}`)
	}
	if r.Header.Get("Cookie") != "UID=private" {
		s.t.Fatal("missing auth")
	}
	switch r.URL.Host + r.URL.Path {
	case "webapi.115.com/files":
		if q.Get("cid") != "42" {
			s.t.Fatal("wrong folder")
		}
		if s.mode == "stale" {
			return ok(`{"state":true,"cid":"42","offset":0,"count":1,"data":[]}`)
		}
		if !s.visible {
			return ok(`{"state":true,"cid":"42","offset":0,"count":0,"data":[]}`)
		}
		return ok(fmt.Sprintf(`{"state":true,"cid":"42","offset":0,"count":1,"data":[{"n":"fixture.mp4","fid":"98","cid":"42","s":%d,"pc":"pick","sha":"%s"}]}`, len(s.data), hash(s.data)))
	case "proapi.115.com/app/uploadinfo":
		if s.mode == "wronguser" {
			return ok(`{"state":true,"user_id":13,"userkey":"key"}`)
		}
		return ok(`{"state":true,"user_id":12,"userkey":"key","upload_allowed":true}`)
	case "uplb.115.com/3.0/gettoken.php":
		s.tokens++
		return ok(fmt.Sprintf(`{"StatusCode":"200","AccessKeyID":"test","AccessKeySecret":"fixture","SecurityToken":"temporary%d","Expiration":"%s"}`, s.tokens, time.Now().Add(time.Hour).UTC().Format(time.RFC3339)))
	}
	return nil, errors.New("unexpected test request")
}
func TestWebCDNDeadline(t *testing.T) {
	s := &archiveService{t: t, data: []byte("fixture"), visible: true, mode: "timeout"}
	a, err := NewWebArchive("42", "12", "UID=private", s, nil)
	if err != nil {
		t.Fatal(err)
	}
	a.codec = s
	ctx, cancel := context.WithTimeout(t.Context(), 250*time.Millisecond)
	defer cancel()
	_, _, err = a.Read(ctx, "fixture.mp4", "98", 7, "GET", "bytes=0-0", "unit")
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatal("CDN timeout lost before archive verification")
	}
}

func TestWebPlaybackDirectOrRelay(t *testing.T) {
	for _, mode := range []string{"net", "single", "lookalike", "foreign"} {
		s := &archiveService{t: t, data: []byte("fixture"), visible: true, mode: mode}
		a, e := NewWebArchive("42", "12", "UID=private", s, nil)
		if e != nil {
			t.Fatal(e)
		}
		a.codec = s
		resp, link, e := a.Playback(t.Context(), "fixture.mp4", "98", 7, "GET", "", "unit")
		switch mode {
		case "net":
			if resp != nil || e != nil || link != "https://test.115cdn.net/body" {
				t.Fatal("expected safe direct link")
			}
		case "single":
			if resp == nil || e != nil || link != "" {
				t.Fatal("expected credentialed relay")
			}
			resp.Body.Close()
		default:
			if e == nil || link != "" || resp != nil {
				t.Fatal("unsafe redirect")
			}
		}
	}
}

func TestWebUploadLifecycle(t *testing.T) {
	for _, mode := range []string{"single", "rapid", "multipart", "interrupted", "throttled", "refresh", "abort", "lost", "wrong", "range", "stale", "foreign", "wronguser", "net", "lookalike", "rotated", "large-rotated", "partial", "wrong-id"} {
		t.Run(mode, func(t *testing.T) {
			s := &archiveService{t: t, mode: mode, data: []byte("fixture")}
			switch mode {
			case "multipart", "interrupted", "throttled", "abort", "refresh", "lost", "large-rotated":
				s.data = bytes.Repeat([]byte{44}, int(2*partSize)+123)
			}
			a, e := NewWebArchive("42", "12", "UID=private", s, nil)
			if e != nil {
				t.Fatal(e)
			}
			a.codec = s
			f, e := os.Create(filepath.Join(t.TempDir(), "data"))
			if e != nil {
				t.Fatal(e)
			}
			defer f.Close()
			if _, e = f.Write(s.data); e != nil {
				t.Fatal(e)
			}
			var progress meter.Tracker
			ctx := meter.Track(t.Context(), &progress)
			meter.Begin(ctx, "upload")
			size := int64(len(s.data))
			id, e := a.Put(ctx, "fixture.mp4", f, size, hash(s.data))
			switch mode {
			case "range", "wronguser", "stale":
				if e == nil || s.tokens != 0 {
					t.Fatal("invalid input uploaded")
				}
				return
			case "abort":
				if e == nil || s.aborts != 1 || s.commits != 0 {
					t.Fatal("part failure not isolated", e, s.aborts)
				}
				return
			case "throttled":
				if !errors.Is(e, ResponseError(429)) || s.parts != 1 || s.aborts != 1 || s.commits != 0 || id != "" {
					t.Fatalf("rate limit: %v parts=%d aborts=%d commits=%d", e, s.parts, s.aborts, s.commits)
				}
				return
			case "wrong", "partial", "wrong-id":
				if !errors.Is(e, ErrWebConflict) {
					t.Fatal("wrong directory accepted", e)
				}
				return
			case "lost":
				if !errors.Is(e, ErrUncertain) || s.aborts != 0 || s.commits != 1 {
					t.Fatal("lost receipt", e)
				}
				id = ""
			default:
				if e != nil || id != "98" {
					t.Fatal("upload", e, id)
				}
			}
			_, sent := progress.Snapshot()
			if mode == "interrupted" && (s.parts != 6 || s.aborts != 0 || s.commits != 1 || sent != size) {
				t.Fatal("lost multipart progress", s.parts, s.aborts, s.commits, sent)
			}
			if mode == "rapid" && sent != 0 || (mode == "multipart" || mode == "refresh" || mode == "rotated") && sent != size {
				t.Fatal("wrong byte count", sent, size)
			}
			if mode == "rapid" && (s.tokens != 0 || s.commits != 0 || s.inits != 2) {
				t.Fatal("rapid upload sent bytes")
			}
			if mode == "multipart" && s.parts != 3 || mode == "refresh" && (s.tokens != 2 || s.parts != 4) {
				t.Fatal("parts", s.parts, s.tokens)
			}
			resp, remote, e := a.Read(ctx, "fixture.mp4", id, size, "GET", "", "unit")
			if mode == "foreign" || mode == "lookalike" {
				if e == nil {
					t.Fatal("offsite URL")
				}
				return
			}
			if e != nil || remote != "98" {
				t.Fatal("readback", e)
			}
			b, e := io.ReadAll(resp.Body)
			resp.Body.Close()
			if e != nil || !bytes.Equal(b, s.data) {
				t.Fatal("remote content mismatch")
			}
			if _, e = a.Put(ctx, "fixture.mp4", f, size, hash(s.data)); !errors.Is(e, ErrWebConflict) || s.commits > 1 {
				t.Fatal("duplicate write")
			}
		})
	}
}
func TestWebPartBounds(t *testing.T) {
	for _, size := range []int64{p115MultipartThreshold + 1, 10001 * partSize, p115MaxMultipartObjectSize} {
		plan, e := planP115Multipart(size)
		if e != nil || len(plan) > 10000 {
			t.Fatal("bad plan", e)
		}
		var offset int64
		for i, p := range plan {
			if p.offset != offset || p.number != i+1 {
				t.Fatal("part gap")
			}
			offset += p.size
		}
		if offset != size {
			t.Fatal("size")
		}
	}
	if _, e := planP115Multipart(p115MaxMultipartObjectSize + 1); e == nil {
		t.Fatal("oversized plan")
	}
}

// Exercise the real SDK request path without sending any traffic to 115.
func TestWebWireRejection(t *testing.T) {
	var initCalls, linkCalls int
	transport := webStub(func(r *http.Request) *http.Response {
		if r.Header.Get("Cookie") != "UID=fixture" || r.Method != "POST" {
			t.Fatal("missing account")
		}
		switch r.URL.Host + r.URL.Path {
		case "uplb.115.com/4.0/initupload.php":
			initCalls++
			b, e := io.ReadAll(r.Body)
			if e != nil || len(b) == 0 || r.URL.Query().Get("k_ec") == "" {
				t.Fatal("missing upload envelope")
			}
			return reply(r, 200, "invalid")
		case "proapi.115.com/app/chrome/downurl":
			linkCalls++
			if r.FormValue("data") == "" {
				t.Fatal("missing link envelope")
			}
			return reply(r, 200, `{"state":true,"data":"invalid"}`)
		}
		t.Fatal("unexpected endpoint")
		return nil
	})
	a, e := NewWebArchive("42", "12", "UID=fixture", transport, nil)
	if e != nil {
		t.Fatal(e)
	}
	if _, e = a.codec.init(t.Context(), a, url.Values{"t": {"1798368800000"}}, "35.6.0.3"); e == nil {
		t.Fatal("malformed init accepted")
	}
	if _, _, e = a.codec.link(t.Context(), a, "test", "unit"); e == nil {
		t.Fatal("malformed link accepted")
	}
	if initCalls != 1 || linkCalls != 1 {
		t.Fatal("SDK requests not exercised")
	}
}
