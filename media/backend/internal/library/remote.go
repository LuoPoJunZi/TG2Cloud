package library

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

var errAbsent = errors.New("remote object missing")
var errConflict = errors.New("remote verification failed")
var errAuth = errors.New("authorization unavailable")
var errLimited = errors.New("rate limited")

func classifyHTTP(err error) error {
	if errors.Is(err, p115.ErrReauthorize) {
		return errAuth
	}
	if errors.Is(err, p115.ErrWebConflict) {
		return errConflict
	}
	var code p115.ResponseError
	if errors.As(err, &code) {
		switch code {
		case 401, 403:
			return errAuth
		case 429:
			return errLimited
		}
	}
	return err
}

type webStore interface {
	Put(context.Context, string, *os.File, int64, string) (string, error)
	Read(context.Context, string, string, int64, string, string, string) (*http.Response, string, error)
}
type remote struct {
	account            string
	capacityDir        string
	etag               string
	web                webStore
	client             *http.Client
	native             *p115.Archive
	base, user, secret string
}

// CheckDrive lists metadata only. It never creates or removes a test object.
func (l *Library) CheckDrive(ctx context.Context, name string) error {
	ctx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()
	var d Drive
	if err := l.db.QueryRowContext(ctx, "SELECT name,kind,folder,readonly FROM drives WHERE name=?", name).Scan(&d.Name, &d.Kind, &d.Folder, &d.ReadOnly); err != nil {
		return err
	}
	if d.Kind == "115web" {
		c, e := l.credentials(ctx, d.Name)
		if e != nil || !webAccount(c.account) {
			return errAuth
		}
		_, _, e = p115.WebFolders(ctx, l.transport, c.Cookie, d.Folder, 0)
		l.noteWebFailure(ctx, c.account, c, e)
		return e
	}
	r, err := l.connect(ctx, d)
	if err != nil {
		return err
	}
	return r.check(ctx)
}
func (r remote) check(ctx context.Context) error {
	return r.checkQuota(ctx, nil)
}

type driveQuota struct{ used, available *int64 }

func (r remote) checkQuota(ctx context.Context, q *driveQuota) error {
	if r.native != nil {
		return r.native.Check(ctx)
	}
	var body io.Reader
	if q != nil {
		body = strings.NewReader(`<propfind xmlns="DAV:"><prop><resourcetype/><quota-used-bytes/><quota-available-bytes/></prop></propfind>`)
	}
	req, err := http.NewRequestWithContext(ctx, "PROPFIND", r.base+"/", body)
	if err != nil {
		return errors.New("invalid WebDAV directory")
	}
	req.SetBasicAuth(r.user, r.secret)
	if q != nil {
		req.Header.Set("Content-Type", "application/xml")
	}
	req.Header.Set("Depth", "0")
	resp, err := r.client.Do(req)
	if err != nil {
		return errors.New("WebDAV connection failed")
	}
	defer resp.Body.Close()
	if resp.StatusCode == 401 || resp.StatusCode == 403 {
		return errAuth
	}
	if resp.StatusCode == 429 {
		return errLimited
	}
	var result struct {
		Props []struct {
			Used       string    `xml:"prop>quota-used-bytes"`
			Available  string    `xml:"prop>quota-available-bytes"`
			Status     string    `xml:"status"`
			Collection *struct{} `xml:"prop>resourcetype>collection"`
		} `xml:"response>propstat"`
	}
	if resp.StatusCode == 207 && xml.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&result) == nil {
		for _, p := range result.Props {
			if p.Collection != nil && strings.Contains(p.Status, " 200 ") {
				if q != nil {
					if n, e := strconv.ParseInt(strings.TrimSpace(p.Used), 10, 64); e == nil && n >= 0 {
						q.used = &n
					}
					if n, e := strconv.ParseInt(strings.TrimSpace(p.Available), 10, 64); e == nil && n >= 0 {
						q.available = &n
					}
				}
				return nil
			}
		}
	}
	return fmt.Errorf("WebDAV directory not confirmed (HTTP %d)", resp.StatusCode)
}

type managed115 struct {
	http.RoundTripper
	lib     *Library
	account string
}

func (m managed115) AccessToken(ctx context.Context, rejected string) (string, error) {
	c, err := m.lib.resolve(ctx, m.account, rejected)
	return c.Access, err
}
func (l *Library) connect(ctx context.Context, d Drive) (remote, error) {
	c, err := l.credentials(ctx, d.Name)
	if err != nil {
		return remote{}, err
	}
	return l.makeRemote(d, c)
}
func (l *Library) makeRemote(d Drive, c credential) (remote, error) {
	if d.Kind == "115web" {
		if !webAccount(c.account) || !c.valid(c.account) || d.validate() != nil {
			return remote{}, errAuth
		}
		web, e := p115.NewWebArchive(d.Folder, strings.TrimPrefix(c.account, "web115:"), c.Cookie, l.transport, func(ctx context.Context) { l.noteWebFailure(ctx, c.account, c, p115.ErrReauthorize) })
		return remote{web: web, capacityDir: l.files, account: c.account}, e
	}
	if c.Cookie != "" {
		return remote{}, errAuth
	}
	if err := d.validate(); err != nil {
		return remote{}, err
	}
	prefix := "TG2CLOUD_MEDIA_" + d.Name
	r := remote{account: c.account, client: &http.Client{Transport: l.transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	if d.Kind == "115" {
		var err error
		if c.Access == "" {
			c.Access = os.Getenv(prefix + "_TOKEN")
		}
		t := l.transport
		if c.account != "" {
			t = managed115{t, l, c.account}
		}
		r.native, err = p115.NewArchive(d.Folder, c.Access, t)
		if err != nil {
			return remote{}, errAuth
		}
	} else {
		r.base = strings.TrimRight(d.Folder, "/")
		r.user = os.Getenv(prefix + "_USER")
		r.secret = os.Getenv(prefix + "_PASSWORD")
		if c.Access != "" {
			r.user, r.secret = c.Access, c.Refresh
			if l.transport == directTransport {
				r.client.Transport = webTransport
			}
		}
		if r.user == "" || r.secret == "" || strings.Contains(r.user, ":") {
			return remote{}, errAuth
		}
	}
	return r, nil
}
func (r remote) put(ctx context.Context, j Job, f *os.File, sum string) (string, error) {
	if j.ReadOnly {
		return "", errors.New("read-only drive")
	}
	if r.web != nil {
		return r.web.Put(ctx, j.Name, f, j.Size, sum)
	}
	if r.native != nil {
		return r.native.Put(ctx, j.Name, f, j.Size, sum)
	}
	req, err := http.NewRequestWithContext(ctx, "PUT", r.base+"/"+url.PathEscape(j.Name), meter.Section(ctx, f, 0, j.Size))
	if err != nil {
		return "", err
	}
	req.ContentLength = j.Size
	req.SetBasicAuth(r.user, r.secret)
	req.Header.Set("If-None-Match", "*")
	req.Header.Set("Content-Type", "application/octet-stream")
	resp, err := r.client.Do(req)
	if err != nil {
		return "", errors.New("uncertain PUT")
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case 200, 201, 204:
		return j.Name, nil
	case 401, 403:
		return "", errAuth
	case 429:
		return "", errLimited
	default:
		return "", fmt.Errorf("PUT HTTP %d", resp.StatusCode)
	}
}

const checkUA = "TG2Cloud-Media/1"

func (r remote) read(ctx context.Context, j Job, method, span string) (*http.Response, string, error) {
	if r.web != nil {
		resp, id, e := r.web.Read(ctx, j.Name, j.RemoteID, j.Size, method, span, checkUA)
		if errors.Is(e, p115.ErrAbsent) {
			return nil, "", errAbsent
		}
		return resp, id, e
	}
	id := j.Name
	target := r.base + "/" + url.PathEscape(j.Name)
	if r.native != nil {
		var err error
		target, id, err = r.native.Resolve(ctx, j.Name, j.RemoteID, j.Size, checkUA)
		if errors.Is(err, p115.ErrAbsent) {
			return nil, "", errAbsent
		}
		if err != nil {
			return nil, "", err
		}
	} else if j.RemoteID != "" && j.RemoteID != id {
		return nil, "", errConflict
	}
	req, err := http.NewRequestWithContext(ctx, method, target, nil)
	if err != nil {
		return nil, "", err
	}
	if r.native == nil {
		req.SetBasicAuth(r.user, r.secret)
		if r.etag != "" {
			req.Header.Set("If-Match", r.etag)
		}
	}
	req.Header.Set("Accept-Encoding", "identity")
	req.Header.Set("User-Agent", checkUA)
	req.Header.Set("Cache-Control", "no-cache")
	if span != "" {
		req.Header.Set("Range", span)
	}
	resp, err := r.client.Do(req)
	if err != nil {
		if os.IsTimeout(err) {
			return nil, "", context.DeadlineExceeded
		}
		return nil, "", errors.New("remote request failed")
	}
	if resp.StatusCode == 404 && r.native == nil {
		resp.Body.Close()
		return nil, "", errAbsent
	}
	if resp.StatusCode == 429 {
		resp.Body.Close()
		return nil, "", errLimited
	}
	if resp.StatusCode == 401 || resp.StatusCode == 403 {
		resp.Body.Close()
		return nil, "", errAuth
	}
	return resp, id, nil
}

type verifyCount struct{ ctx context.Context }

func (c verifyCount) Write(p []byte) (int, error) {
	meter.VerifiedBytes(c.ctx, len(p))
	return len(p), nil
}

func (r remote) firstByte(ctx context.Context, j Job, wait time.Duration) ([]byte, string, error) {
	probe := ctx
	if r.web != nil {
		var stop context.CancelFunc
		probe, stop = context.WithTimeout(ctx, wait)
		defer stop()
	}
	resp, id, err := r.read(probe, j, "GET", "bytes=0-0")
	if err != nil {
		return nil, "", err
	}
	b, e := io.ReadAll(io.LimitReader(resp.Body, 2))
	resp.Body.Close()
	if probe.Err() != nil {
		return nil, "", probe.Err()
	}
	if resp.StatusCode != 206 || e != nil || len(b) != 1 || resp.Header.Get("Content-Range") != fmt.Sprintf("bytes 0-0/%d", j.Size) {
		return nil, "", errConflict
	}
	return b, id, nil
}

// A full streaming read verifies every byte, including the middle of a video.
// Also require byte-range playback before releasing any local copy.
func (r remote) verify(ctx context.Context, j Job) (string, error) {
	b, id, err := r.firstByte(ctx, j, 45*time.Second)
	// Re-resolve once on a CDN timeout only for an already identified object.
	if r.web != nil && j.RemoteID != "" && ctx.Err() == nil && errors.Is(err, context.DeadlineExceeded) {
		b, id, err = r.firstByte(ctx, j, webReconnect)
	}
	if err != nil {
		return "", err
	}
	j.RemoteID = id
	meter.Begin(ctx, "verify")
	if r.web != nil {
		return r.verifyWeb(ctx, j, b[0])
	}
	resp, _, err := r.read(ctx, j, "GET", "")
	if err != nil {
		if errors.Is(err, errAbsent) {
			return "", errConflict
		}
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 || (resp.ContentLength >= 0 && resp.ContentLength != j.Size) {
		return "", errConflict
	}
	h := sha256.New()
	var first [1]byte
	if _, e := io.ReadFull(resp.Body, first[:]); e != nil || first[0] != b[0] {
		return "", errConflict
	}
	h.Write(first[:])
	meter.VerifiedBytes(ctx, 1)
	n, err := io.Copy(io.MultiWriter(h, verifyCount{ctx}), io.LimitReader(resp.Body, j.Size))
	if err != nil || n != j.Size-1 || hex.EncodeToString(h.Sum(nil)) != j.Video {
		return "", errConflict
	}
	return id, nil
}

// The player requests one byte range. Reject mismatched upstream offsets and lengths.
func byteRange(span string, size int64) (start, end int64, ok bool) {
	if !strings.HasPrefix(span, "bytes=") || size <= 0 {
		return
	}
	left, right, found := strings.Cut(strings.TrimPrefix(span, "bytes="), "-")
	if !found || strings.ContainsAny(left+right, "+- ,") {
		return
	}
	if left == "" {
		count, err := strconv.ParseInt(right, 10, 64)
		if err != nil || count <= 0 {
			return
		}
		return max(0, size-count), size - 1, true
	}
	start, err := strconv.ParseInt(left, 10, 64)
	if err != nil || start < 0 || start >= size {
		return
	}
	end = size - 1
	if right != "" {
		n, e := strconv.ParseInt(right, 10, 64)
		if e != nil || n < start {
			return
		}
		end = min(n, end)
	}
	return start, end, true
}
