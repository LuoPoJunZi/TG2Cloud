// Package meter tracks transient progress without per-chunk database writes.
package meter

import (
	"context"
	"io"
	"sync"
	"sync/atomic"
	"time"
)

type stage struct {
	name                string
	bytes               atomic.Int64
	mu                  sync.Mutex
	start, last         time.Time
	base, resumed, rate int64
}
type Tracker struct{ current atomic.Pointer[stage] }
type key struct{}

func Track(ctx context.Context, t *Tracker) context.Context { return context.WithValue(ctx, key{}, t) }
func Begin(ctx context.Context, name string) {
	if t, ok := ctx.Value(key{}).(*Tracker); ok {
		now := time.Now()
		t.current.Store(&stage{name: name, start: now, last: now})
	}
}

// Restore establishes an offset, not network throughput.
func Restore(ctx context.Context, n int64) {
	if t, ok := ctx.Value(key{}).(*Tracker); ok {
		if s := t.current.Load(); s != nil {
			s.mu.Lock()
			defer s.mu.Unlock()
			s.bytes.Store(n)
			s.base, s.resumed = n, n
			s.start = time.Now()
			s.last = s.start
			s.rate = 0
		}
	}
}

func (s *stage) advance(end int64, now time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if end <= s.bytes.Load() {
		return
	}
	s.bytes.Store(end)
	s.last = now
	if elapsed := now.Sub(s.start); elapsed >= time.Second {
		s.rate = int64(float64(end-s.base) / elapsed.Seconds())
		s.start, s.base = now, end
	}
}

func (t *Tracker) Progress(now time.Time) (name string, n, rate, idle, resumed int64) {
	s := t.current.Load()
	if s == nil {
		return "prepare", 0, 0, 0, 0
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	n = s.bytes.Load()
	if s.name != "upload" {
		return s.name, n, 0, 0, 0
	}
	idle = max(0, int64(now.Sub(s.last)/time.Second))
	rate = s.rate
	if idle >= 5 {
		rate = 0
	}
	return s.name, n, rate, idle, s.resumed
}
func (t *Tracker) Snapshot() (string, int64) {
	if s := t.current.Load(); s != nil {
		return s.name, s.bytes.Load()
	}
	return "prepare", 0
}

type source struct {
	io.ReaderAt
	state *stage
}

// A retry may be sending the same bytes, so the request watchdog is
// independent of the high-water mark shown to the user.
type watchedPart struct {
	io.ReaderAt
	timer *time.Timer
}

const partIdle = 90 * time.Second

func (w watchedPart) ReadAt(p []byte, off int64) (int, error) {
	n, err := w.ReaderAt.ReadAt(p, off)
	if n > 0 {
		w.timer.Reset(partIdle)
	}
	return n, err
}

func Part(ctx context.Context, src io.ReaderAt, off, n int64) (context.Context, *io.SectionReader, func()) {
	child, cancel := context.WithTimeout(ctx, 10*time.Minute)
	timer := time.AfterFunc(partIdle, cancel)
	return child, Section(ctx, watchedPart{src, timer}, off, n), func() { timer.Stop(); cancel() }
}

func (s source) ReadAt(p []byte, off int64) (int, error) {
	n, err := s.ReaderAt.ReadAt(p, off)
	// Both OSS drivers send sequential parts. A repeated range counts once.
	if n > 0 {
		s.state.advance(off+int64(n), time.Now())
	}
	return n, err
}
func Section(ctx context.Context, src io.ReaderAt, off, n int64) *io.SectionReader {
	if t, ok := ctx.Value(key{}).(*Tracker); ok {
		if s := t.current.Load(); s != nil {
			src = source{src, s}
		}
	}
	return io.NewSectionReader(src, off, n)
}
func VerifiedBytes(ctx context.Context, n int) {
	if t, ok := ctx.Value(key{}).(*Tracker); ok {
		if s := t.current.Load(); s != nil {
			s.bytes.Add(int64(n))
		}
	}
}
