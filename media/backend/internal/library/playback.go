package library

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

// Adapted from 91 internal/streamhttp/relay.go and internal/readretry/retry.go,
// 2aeceecb168892596025fbfe17f2dfb5de2bddb0, MIT (c) 2026 nianzhibai.
// See ../drivelogin/LICENSE. Flush the first chunk, reuse a bounded buffer,
// and never restart a response from byte zero after writing video bytes.
var playBuffers = sync.Pool{New: func() any { b := make([]byte, 128<<10); return &b }}

func playbackCopy(ctx context.Context, w http.ResponseWriter, src io.Reader, left int64, first bool, cancelRead context.CancelFunc) (int64, bool) {
	buf := playBuffers.Get().(*[]byte)
	defer playBuffers.Put(buf)
	var sent int64
	idle := time.AfterFunc(30*time.Second, cancelRead)
	defer idle.Stop()
	for sent < left && ctx.Err() == nil {
		n, err := src.Read((*buf)[:min(left-sent, int64(len(*buf)))])
		if n > 0 {
			idle.Reset(30 * time.Second)
			written, e := w.Write((*buf)[:n])
			sent += int64(written)
			if e != nil || written != n {
				return sent, false
			}
			if first {
				if f, ok := w.(http.Flusher); ok {
					f.Flush()
				}
				first = false
			}
		}
		if err != nil || n == 0 {
			break
		}
	}
	return sent, ctx.Err() == nil && sent < left
}

func transientGateway(status int) bool {
	return status == http.StatusBadGateway || status == http.StatusServiceUnavailable || status == http.StatusGatewayTimeout
}

func strongTag(tag string) bool {
	return len(tag) >= 2 && len(tag) <= 512 && tag[0] == '"' && tag[len(tag)-1] == '"' && !strings.ContainsAny(tag[1:len(tag)-1], "\r\n\"")
}

func (r remote) playback(ctx context.Context, j Job, method, span, ua string, direct bool) (*http.Response, string, error) {
	if direct {
		if r.native != nil {
			link, _, err := r.native.Resolve(ctx, j.Name, j.RemoteID, j.Size, ua)
			return nil, link, err
		}
		if web, ok := r.web.(*p115.WebArchive); ok {
			return web.Playback(ctx, j.Name, j.RemoteID, j.Size, method, span, ua)
		}
	}
	resp, _, err := r.read(ctx, j, method, span)
	return resp, "", err
}

func (l *Library) streamRemote(w http.ResponseWriter, req *http.Request, v Video, j Job, etag string) bool {
	ctx, cancel := context.WithTimeout(req.Context(), 6*time.Hour)
	defer cancel()
	r, err := l.connect(ctx, j.Drive)
	if err != nil {
		return false
	}
	r.etag = etag
	span := req.Header.Get("Range")
	start, end := int64(0), j.Size-1
	if span != "" {
		var valid bool
		start, end, valid = byteRange(span, j.Size)
		if !valid {
			return false
		}
	}
	direct := req.URL.Query().Get("relay") != "1"
	started := false
	for attempt := 0; attempt < 2; attempt++ {
		if ctx.Err() != nil {
			return started
		}
		if attempt > 0 {
			select {
			case <-ctx.Done():
				return started
			case <-time.After(250 * time.Millisecond):
			}
			// Unmounted videos cannot issue a new request, even during recovery.
			if j.ReadOnly {
				current, tag, e := l.mountedJob(ctx, v)
				if e != nil || current.Drive != j.Drive || current.RemoteID != j.RemoteID || tag != etag {
					return started
				}
			}
		}
		readCtx, cancelRead := context.WithCancel(ctx)
		defer cancelRead()
		timeout := time.AfterFunc(35*time.Second, cancelRead)
		resp, link, e := r.playback(readCtx, j, req.Method, span, req.UserAgent(), direct && !started)
		if !timeout.Stop() || ctx.Err() != nil {
			if resp != nil {
				resp.Body.Close()
			}
			cancelRead()
			if ctx.Err() != nil {
				return started
			}
			continue
		}
		if e != nil {
			cancelRead()
			if errors.Is(e, context.DeadlineExceeded) {
				continue
			}
			if classifyHTTP(e) == errLimited {
				if !started {
					w.Header().Set("Retry-After", "60")
				}
				return started
			}
			var code p115.ResponseError
			if errors.As(e, &code) && transientGateway(int(code)) {
				continue
			}
			return started
		}
		if resp == nil && link != "" && !started {
			w.Header().Set("Location", link)
			w.WriteHeader(http.StatusFound)
			return true
		}
		if resp == nil {
			return started
		}
		if transientGateway(resp.StatusCode) {
			resp.Body.Close()
			cancelRead()
			if resp.Header.Get("Retry-After") != "" {
				return started
			}
			continue
		}
		if resp.StatusCode == 416 && !started {
			resp.Body.Close()
			w.Header().Set("Content-Range", "bytes */"+strconv.FormatInt(j.Size, 10))
			w.WriteHeader(416)
			return true
		}
		tag := resp.Header.Get("ETag")
		length := end - start + 1
		cr := fmt.Sprintf("bytes %d-%d/%d", start, end, j.Size)
		if resp.Uncompressed || resp.Header.Get("Content-Encoding") != "" && resp.Header.Get("Content-Encoding") != "identity" ||
			r.etag != "" && tag != r.etag && (tag != "" || started && j.Kind == "webdav") ||
			resp.ContentLength >= 0 && resp.ContentLength != length ||
			span != "" && (resp.StatusCode != 206 || resp.Header.Get("Content-Range") != cr) ||
			span == "" && resp.StatusCode != 200 {
			resp.Body.Close()
			return started
		}
		first := !started
		if first {
			if span != "" {
				w.Header().Set("Content-Range", cr)
			}
			w.Header().Set("Content-Length", strconv.FormatInt(length, 10))
			w.Header().Set("Content-Type", v.MIME)
			w.Header().Set("Accept-Ranges", "bytes")
			w.Header().Set("X-Accel-Buffering", "no")
			w.WriteHeader(resp.StatusCode)
			started = true
			if req.Method == "HEAD" {
				resp.Body.Close()
				return true
			}
		}
		if r.etag == "" && strongTag(tag) {
			r.etag = tag
		}
		sent, short := playbackCopy(ctx, w, resp.Body, length, first, cancelRead)
		resp.Body.Close()
		cancelRead()
		if !short {
			return true
		}
		// Resume only with a strong validator or a verified 115 object identity.
		if j.Kind == "webdav" && !strongTag(r.etag) || j.Kind != "webdav" && j.RemoteID == "" {
			return true
		}
		start += sent
		span = fmt.Sprintf("bytes=%d-%d", start, end)
	}
	return started
}
