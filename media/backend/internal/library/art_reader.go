package library

import (
	"context"
	"crypto/rand"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
)

const (
	relayPrefix       = "http://127.0.0.1:"
	artBlock    int64 = 512 << 10
	artItem     int64 = 24 << 20
	artDaily    int64 = 256 << 20
	artCache    int64 = 128 << 20
)

// All decoders for one video share aligned blocks. Never spool a remote
// original to disk or pass a provider URL, token or cookie to FFmpeg.
type artReader struct {
	ctx       context.Context
	l         *Library
	job       Job
	source    remote
	token     string
	mu        sync.Mutex
	blocks    map[int64][]byte
	used      int64
	failed    error
	download  *http.Request
	refreshed bool
}

// Reuse only the validated CDN request of this single 115 job. Rebuilding
// it for every seek would trigger another directory walk and URL exchange.
func (a *artReader) fetch(span string) (*http.Response, error) {
	if a.download != nil {
		req := a.download.Clone(a.ctx)
		req.Header.Set("Range", span)
		client := http.Client{Transport: a.l.transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		if resp.StatusCode == 429 {
			resp.Body.Close()
			return nil, errLimited
		}
		return resp, nil
	}
	resp, _, err := a.source.read(a.ctx, a.job, "GET", span)
	if err != nil {
		return nil, err
	}
	if (a.source.native != nil || a.source.web != nil) && resp.StatusCode == 206 && resp.Request != nil && resp.Request.URL.Scheme == "https" && resp.Request.Header.Get("Authorization") == "" {
		a.download = resp.Request.Clone(a.ctx)
	}
	return resp, nil
}

func (a *artReader) readBlock(start int64) ([]byte, error) {
	if data, ok := a.blocks[start]; ok {
		return data, nil
	}
	if a.failed != nil {
		return nil, a.failed
	}
	size := min(artBlock, a.job.Size-start)
	if a.used+size > artItem {
		return nil, errLimit
	}
	// Debit before the request. A crash or short response cannot reset a
	// reservation. A stopped or replaced mount can no longer reserve blocks.
	res, err := a.l.db.ExecContext(a.ctx, `UPDATE art_budget SET
 used=CASE WHEN day<unixepoch()/86400 THEN ? ELSE used+? END, day=unixepoch()/86400
 WHERE (SELECT paused FROM art_config)=0
 AND day<=unixepoch()/86400 AND (day<unixepoch()/86400 OR used+?<=(SELECT daily*1048576 FROM art_config))
 AND EXISTS(SELECT 1 FROM indexed_media i JOIN art_enabled e ON e.mount=i.mount
 WHERE i.video=? AND i.present=1 AND e.token=?)`, size, size, size, a.job.Video, a.token)
	if err != nil {
		return nil, err
	}
	if n, _ := res.RowsAffected(); n != 1 {
		return nil, errLimit
	}
	a.used += size
	end := start + size - 1
	cached := a.download != nil
	resp, err := a.fetch(fmt.Sprintf("bytes=%d-%d", start, end))
	if err != nil {
		return nil, err
	}
	// One refresh per preview. Re-enter the normal reservation path so a
	// paused mount or exhausted quota cannot issue the replacement request.
	if cached && !a.refreshed && transientGateway(resp.StatusCode) && resp.Header.Get("Retry-After") == "" {
		resp.Body.Close()
		a.refreshed = true
		a.download = nil
		return a.readBlock(start)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 206 || resp.Header.Get("Content-Range") != fmt.Sprintf("bytes %d-%d/%d", start, end, a.job.Size) || resp.ContentLength >= 0 && resp.ContentLength != size || resp.Uncompressed {
		return nil, errConflict
	}
	if tag := resp.Header.Get("ETag"); a.source.etag != "" && tag != "" && tag != a.source.etag {
		return nil, errConflict
	}
	b := make([]byte, size)
	if _, err = io.ReadFull(resp.Body, b); err != nil {
		return nil, err
	}
	a.blocks[start] = b
	return b, nil
}
func (a *artReader) ReadAt(p []byte, off int64) (int, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	n := 0
	for n < len(p) {
		if off < 0 || off >= a.job.Size {
			return n, io.EOF
		}
		if err := a.ctx.Err(); err != nil {
			return n, err
		}
		start := off - off%artBlock
		b, err := a.readBlock(start)
		if err != nil {
			a.failed = err
			return n, err
		}
		count := copy(p[n:], b[off-start:])
		n += count
		off += int64(count)
	}
	return n, nil
}

func (a *artReader) serve() (string, func(), error) {
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return "", nil, err
	}
	path := "/" + rand.Text()
	srv := &http.Server{ReadHeaderTimeout: 3 * time.Second, IdleTimeout: 3 * time.Second, MaxHeaderBytes: 8192,
		ConnContext: func(ctx context.Context, c net.Conn) context.Context {
			// Bound speculative reads after FFmpeg has enough bytes for a frame.
			if tcp, ok := c.(*net.TCPConn); ok {
				_ = tcp.SetWriteBuffer(32768)
			}
			return ctx
		},
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != path || r.Host != ln.Addr().String() || (r.Method != "GET" && r.Method != "HEAD") || strings.Contains(r.Header.Get("Range"), ",") {
				http.NotFound(w, r)
				return
			}
			w.Header().Set("Content-Type", "application/octet-stream")
			http.ServeContent(w, r, "media", time.Time{}, io.NewSectionReader(a, 0, a.job.Size))
		})}
	go srv.Serve(ln)
	return "http://" + ln.Addr().String() + path, func() { _ = srv.Close() }, nil
}
