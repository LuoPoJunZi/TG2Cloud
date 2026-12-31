package library

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"sync/atomic"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
)

const (
	webIdle           = 14 * time.Second
	webReconnect      = 17 * time.Second
	webResumeAttempts = 12
	webTailLimit      = 8 << 20
)

// Each active verifier exclusively owns its tail until both readers exit.
// The pool can discard idle buffers at GC; the logical length is always reset.
var readbackTails = sync.Pool{New: func() any { return new(bytes.Buffer) }}

func parallelReadback(j Job, memory int64) bool {
	return j.Size >= 8<<20 && j.Attempts == 0 && (memory < 0 || memory >= 256*mib)
}

// Only the Cookie archive verifier retries. Playback, OAuth and WebDAV retain
// their own range semantics. Never re-enter the upload path from a read retry.
func (r remote) verifyWeb(ctx context.Context, j Job, first byte) (string, error) {
	if j.RemoteID == "" || j.Size <= 0 {
		return "", errConflict
	}
	h := sha256.New()
	// A slow prefix can still use the entire retry budget if the tail completed.
	var retries atomic.Int32
	// After a failed job, retry at lower concurrency only once its cooldown
	// has elapsed. A bad range never counts as successful verification.
	memory := int64(-1)
	if r.capacityDir != "" && parallelReadback(j, memory) {
		_, memory = hostCapacity(r.capacityDir)
	}
	if !parallelReadback(j, memory) {
		if err := r.webRange(ctx, j, 0, j.Size, first, h, &retries); err != nil {
			return "", err
		}
	} else {
		// Stream the prefix directly into SHA-256. Only the suffix needs to
		// wait in memory, regardless of video length or completion order.
		cut := j.Size - min(j.Size/2, webTailLimit)
		tail := readbackTails.Get().(*bytes.Buffer)
		defer readbackTails.Put(tail)
		tail.Reset()
		if tail.Cap() < int(j.Size-cut) {
			// Buffer.Grow may double an older allocation past the tail cap.
			*tail = *bytes.NewBuffer(make([]byte, 0, j.Size-cut))
		}
		pair, cancel := context.WithCancelCause(ctx)
		defer cancel(nil)
		done := make(chan struct{})
		go func() {
			defer close(done)
			if err := r.webRange(pair, j, cut, j.Size, first, tail, &retries); err != nil {
				cancel(err)
			}
		}()
		if err := r.webRange(pair, j, 0, cut, first, h, &retries); err != nil {
			cancel(err)
		}
		<-done
		if err := context.Cause(pair); err != nil {
			return "", err
		}
		h.Write(tail.Bytes())
	}
	if hex.EncodeToString(h.Sum(nil)) != j.Video {
		return "", errConflict
	}
	return j.RemoteID, nil
}

func (r remote) webRange(ctx context.Context, j Job, offset, end int64, first byte, dst io.Writer, retries *atomic.Int32) error {
	block := playBuffers.Get().(*[]byte)
	defer playBuffers.Put(block)
	buf := *block
	for attempt := 0; ; attempt++ {
		if attempt > 1 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(2 * time.Second):
			}
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
		next, err := r.webSegment(ctx, j, offset, end, attempt > 0, first, dst, buf)
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if err == nil {
			return nil
		}
		if errors.Is(err, errAbsent) {
			return errConflict
		}
		switch classifyHTTP(err) {
		case errAuth, errLimited, errConflict:
			return err
		}
		if next >= end || retries.Add(1) > webResumeAttempts {
			return err
		}
		offset = next
	}
}

// Re-resolve the same file on every attempt and require exactly the missing
// suffix. A watchdog cancels the HTTP request itself, unblocking a stalled Read.
func (r remote) webSegment(parent context.Context, j Job, offset, end int64, resume bool, first byte, dst io.Writer, buf []byte) (int64, error) {
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	span := ""
	if resume || offset != 0 || end != j.Size {
		span = fmt.Sprintf("bytes=%d-%d", offset, end-1)
	}
	wait := 45 * time.Second
	if resume {
		wait = webReconnect
	}
	timer := time.AfterFunc(wait, cancel)
	defer timer.Stop()
	resp, id, err := r.read(ctx, j, "GET", span)
	if err != nil {
		return offset, err
	}
	defer resp.Body.Close()
	if id != j.RemoteID || resp.ContentLength >= 0 && resp.ContentLength != end-offset {
		return offset, errConflict
	}
	if span != "" {
		if resp.StatusCode != http.StatusPartialContent || resp.Header.Get("Content-Range") != fmt.Sprintf("bytes %d-%d/%d", offset, end-1, j.Size) {
			return offset, errConflict
		}
	} else if resp.StatusCode != http.StatusOK {
		return offset, errConflict
	}

	timer.Reset(webIdle)
	for {
		if ctx.Err() != nil {
			return offset, ctx.Err()
		}
		n, e := resp.Body.Read(buf)
		if n > 0 {
			if int64(n) > end-offset || offset == 0 && buf[0] != first {
				return offset, errConflict
			}
			timer.Reset(webIdle)
			if written, err := dst.Write(buf[:n]); err != nil || written != n {
				return offset, errConflict
			}
			offset += int64(n)
			meter.VerifiedBytes(ctx, n)
		}
		if e == io.EOF {
			if offset == end {
				return offset, nil
			}
			return offset, io.ErrUnexpectedEOF
		}
		if e != nil {
			return offset, e
		}
	}
}
