package library

import (
	"bytes"
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

// Loopback comparison, with a small initial packet followed by a simulated
// network wait. Measure time to first byte independently of total transfer.
func BenchmarkPlaybackRelay(b *testing.B) {
	data := make([]byte, 1<<20)
	for _, name := range []string{"CopyN", "Pooled"} {
		b.Run(name, func(b *testing.B) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Length", "1048576")
				source := io.MultiReader(bytes.NewReader(data[:1024]), &delayedPacket{Reader: bytes.NewReader(data[1024:])})
				if name == "CopyN" {
					_, _ = io.CopyN(w, source, int64(len(data)))
					return
				}
				ctx, cancel := context.WithCancel(r.Context())
				defer cancel()
				playbackCopy(ctx, w, source, int64(len(data)), true, cancel)
			}))
			defer srv.Close()
			client := srv.Client()
			b.SetBytes(int64(len(data)))
			var total time.Duration
			b.ResetTimer()
			for b.Loop() {
				start := time.Now()
				resp, err := client.Get(srv.URL)
				if err != nil {
					b.Fatal(err)
				}
				var first [1]byte
				_, err = io.ReadFull(resp.Body, first[:])
				total += time.Since(start)
				n, e := io.Copy(io.Discard, resp.Body)
				resp.Body.Close()
				if err != nil || e != nil || n != int64(len(data)-1) {
					b.Fatal("short transfer")
				}
			}
			b.ReportMetric(float64(total.Microseconds())/float64(b.N), "us/first-byte")
		})
	}
}

type delayedPacket struct {
	*bytes.Reader
	waited bool
}

func (p *delayedPacket) Read(buf []byte) (int, error) {
	if !p.waited {
		p.waited = true
		time.Sleep(10 * time.Millisecond)
	}
	return p.Reader.Read(buf)
}
