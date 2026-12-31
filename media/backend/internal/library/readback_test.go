package library

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"testing"
	"testing/synctest"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

type blockedBody struct{ ctx context.Context }

func (b blockedBody) Read([]byte) (int, error) { <-b.ctx.Done(); return 0, b.ctx.Err() }

type brokenWeb struct {
	memoryWeb
	t     *testing.T
	mode  string
	calls int
}

func (w *brokenWeb) Read(ctx context.Context, name, id string, size int64, method, span, ua string) (*http.Response, string, error) {
	w.calls++
	if w.calls == 1 {
		return w.memoryWeb.Read(ctx, name, id, size, method, span, ua)
	}
	if id != "112" {
		w.t.Fatal("missing pinned remote id")
	}
	data := w.payload
	r := &http.Response{Header: make(http.Header), ContentLength: size, StatusCode: 200}
	if w.calls == 2 {
		if span != "" {
			w.t.Fatal("expected initial full read")
		}
		r.Body = io.NopCloser(io.MultiReader(bytes.NewReader(data[:3]), blockedBody{ctx}))
		return r, id, nil
	}
	offset := 3
	if w.mode == "twice" && w.calls == 4 {
		offset = 6
	}
	if span != fmt.Sprintf("bytes=%d-%d", offset, size-1) {
		w.t.Fatalf("unexpected range %q", span)
	}
	r.StatusCode = 206
	r.Header.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", offset, size-1, size))
	r.ContentLength = size - int64(offset)
	body := data[offset:]
	switch w.mode {
	case "twice":
		if w.calls == 3 {
			body = body[:3]
		}
	case "unreachable":
		return nil, "", errors.New("offline")
	case "timeout":
		if w.calls == 3 {
			<-ctx.Done()
			return nil, "", ctx.Err()
		}
	case "auth":
		return nil, "", p115.ErrReauthorize
	case "limit":
		return nil, "", p115.ResponseError(429)
	case "gone":
		return nil, "", p115.ErrAbsent
	case "id":
		id = "113"
	case "offset":
		r.Header.Set("Content-Range", "bytes 2-8/9")
	case "total":
		r.Header.Set("Content-Range", "bytes 3-8/10")
	case "length":
		r.ContentLength++
	case "ignored":
		r.StatusCode = 200
	case "hash":
		body = []byte("BROKEN")
	case "extra":
		r.ContentLength = -1
		body = append(bytes.Clone(body), 'x')
	}
	r.Body = io.NopCloser(bytes.NewReader(body))
	return r, id, nil
}
func TestCookieReadbackResume(t *testing.T) {
	for _, mode := range []string{"ok", "twice", "timeout", "unreachable", "auth", "limit", "gone", "id", "offset", "total", "length", "ignored", "hash", "extra", "cancel"} {
		t.Run(mode, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				w := &brokenWeb{memoryWeb: memoryWeb{payload: []byte("123456789")}, t: t, mode: mode}
				j := Job{Video: fmt.Sprintf("%x", sha256.Sum256(w.payload)), Size: 9}
				ctx, cancel := context.WithTimeout(t.Context(), 10*time.Minute)
				defer cancel()
				if mode == "cancel" {
					time.AfterFunc(time.Second, cancel)
				}
				id, err := (remote{web: w}).verify(ctx, j)
				switch mode {
				case "ok", "twice", "timeout":
					if err != nil || id != "112" {
						t.Fatalf("could not resume %v, reads %d", err, w.calls)
					}
				case "cancel":
					if !errors.Is(err, context.Canceled) || w.calls != 2 {
						t.Fatal("cancellation ignored")
					}
				case "unreachable":
					if err == nil || w.calls != 14 {
						t.Fatalf("retry budget %d", w.calls)
					}
				case "auth", "limit":
					if w.calls != 3 || !(errors.Is(classifyHTTP(err), errAuth) || errors.Is(classifyHTTP(err), errLimited)) {
						t.Fatal("cooldown not respected")
					}
				default:
					if !errors.Is(err, errConflict) || w.calls != 3 {
						t.Fatalf("unsafe resume %v reads=%d", err, w.calls)
					}
				}
				if w.writes != 0 || (err != nil && id != "") {
					t.Fatal("changed object")
				}
			})
		})
	}
}
