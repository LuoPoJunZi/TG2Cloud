// Adapted from nianzhibai/91 backend/internal/drives/p115/{upload,multipart}.go
// at 2aeceecb168892596025fbfe17f2dfb5de2bddb0. Copyright (c) 2026 nianzhibai.
// MIT license: ../drivelogin/LICENSE.
package p115

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/SheltonZhu/115driver/pkg/crypto/m115"
)

const (
	uploadInfoURL = "https://proapi.115.com/app/uploadinfo"
	appVersionURL = "https://appversion.115.com/1/web/1.0/api/chrome"
	uploadInitURL = "https://uplb.115.com/4.0/initupload.php"
	ossTokenURL   = "https://uplb.115.com/3.0/gettoken.php"
	downloadURL   = "https://proapi.115.com/app/chrome/downurl"
)

var errWeb = errors.New("invalid 115 web service response")
var ErrWebConflict = errors.New("115 web object identity mismatch")
var ErrUncertain = errors.New("115 upload outcome unknown; reconcile directory before retry")

type WebArchive struct {
	transport           http.RoundTripper
	folder, uid, cookie string
	expired             func(context.Context)
	// The service codec is replaced only in offline protocol tests.
	codec webCodec
}

func NewWebArchive(folder, uid, cookie string, t http.RoundTripper, expired func(context.Context)) (*WebArchive, error) {
	if !decimal.MatchString(folder) || !decimal.MatchString(uid) || cookie == "" || t == nil {
		return nil, errWeb
	}
	return &WebArchive{t, folder, uid, cookie, expired, serviceCodec{}}, nil
}

func (a *WebArchive) authError(ctx context.Context) error {
	if a.expired != nil {
		a.expired(ctx)
	}
	return ErrReauthorize
}

// None of these requests share a cookie jar with OSS or the content hosts.
func (a *WebArchive) control(ctx context.Context, endpoint string, q url.Values, body io.Reader, ua string) ([]byte, []*http.Cookie, error) {
	switch endpoint {
	case uploadInfoURL, appVersionURL, uploadInitURL, ossTokenURL, downloadURL:
	default:
		return nil, nil, errWeb
	}
	method := "GET"
	if body != nil {
		method = "POST"
	}
	target := endpoint
	if len(q) > 0 {
		target += "?" + q.Encode()
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	req, e := http.NewRequestWithContext(ctx, method, target, body)
	if e != nil {
		return nil, nil, errWeb
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	if endpoint != appVersionURL {
		req.Header.Set("Cookie", a.cookie)
	}
	req.Header.Set("User-Agent", ua)
	resp, e := client(a.transport).Do(req)
	if e != nil {
		return nil, nil, errWeb
	}
	defer resp.Body.Close()
	if resp.StatusCode == 401 && endpoint != appVersionURL {
		return nil, nil, a.authError(ctx)
	}
	if resp.StatusCode != 200 {
		return nil, nil, ResponseError(resp.StatusCode)
	}
	const limit = 2 << 20
	b, e := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if e != nil || len(b) > limit || len(b) == 0 {
		return nil, nil, errWeb
	}
	return b, resp.Cookies(), nil
}

// Only a complete listing is evidence of absence. Directory IDs are not file IDs.
func (a *WebArchive) lookup(ctx context.Context, name string) (object, error) {
	return a.list(ctx, name, nil)
}

func (a *WebArchive) list(ctx context.Context, name string, visit func(Entry) error) (object, error) {
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	var found object
	seen := map[string]bool{}
	total := -1
	for offset := 0; ; {
		r, e := webRequest(ctx, a.transport, webFiles, a.cookie, url.Values{"cid": {a.folder}, "offset": {strconv.Itoa(offset)}, "limit": {"500"}, "show_dir": {"1"}, "o": {"file_name"}, "asc": {"1"}, "format": {"json"}})
		if e == ErrReauthorize {
			return object{}, a.authError(ctx)
		}
		if e != nil {
			return object{}, e
		}
		var items []struct {
			ID   json.RawMessage `json:"fid"`
			CID  json.Number
			PID  json.Number
			Name string      `json:"n"`
			Size json.Number `json:"s"`
			Pick string      `json:"pc"`
			Hash string      `json:"sha"`
		}
		count, e := r.Count.Int64()
		if e != nil || r.CID.String() != a.folder || r.Offset.String() != strconv.Itoa(offset) || json.Unmarshal(r.Data, &items) != nil || items == nil || count > 100000 || int64(offset+len(items)) > count || total >= 0 && int64(total) != count || len(items) == 0 && count != 0 {
			return object{}, errWeb
		}
		total = int(count)
		for _, item := range items {
			if item.Name == "" {
				return object{}, errWeb
			}
			id := strings.Trim(string(item.ID), "\"")
			dir := id == "" || id == "0"
			if dir {
				id = "dir:" + item.CID.String()
				if !decimal.MatchString(item.CID.String()) {
					return object{}, errWeb
				}
			} else if !decimal.MatchString(id) || item.CID.String() != a.folder {
				return object{}, errWeb
			}
			if seen[id] {
				return object{}, errWeb
			}
			seen[id] = true
			if visit != nil {
				if dir {
					if item.PID.String() != a.folder {
						return object{}, errListing
					}
					id = item.CID.String()
				}
				size, parseErr := item.Size.Int64()
				if !dir && (parseErr != nil || size < 0) {
					return object{}, errListing
				}
				if err := visit(Entry{id, item.Name, size, dir}); err != nil {
					return object{}, err
				}
				continue
			}
			if item.Name != name {
				continue
			}
			if dir || found.ID != "" || item.Pick == "" || len(item.Hash) != 40 {
				return object{}, ErrWebConflict
			}
			found = object{ID: json.Number(id), Parent: item.CID, Kind: "1", Name: name, Size: item.Size, Pick: item.Pick, SHA1: item.Hash}
		}
		offset += len(items)
		if offset == total {
			return found, nil
		}
	}
}

func (a *WebArchive) Put(ctx context.Context, name string, f *os.File, size int64, sum string) (string, error) {
	if size <= 0 || len(sum) != 40 || validateP115UploadSize(size) != nil {
		return "", errWeb
	}
	auth, version, e := a.uploadAuth(ctx, size)
	if e != nil {
		return "", e
	}
	existing, e := a.lookup(ctx, name)
	if e != nil {
		return "", e
	}
	if existing.ID != "" {
		return "", ErrWebConflict
	}
	previous, e := loadTicket(ctx)
	if e != nil {
		return "", e
	}
	var t ticket
	if previous != nil {
		if size <= p115MultipartThreshold {
			return "", ErrWebConflict
		}
		t = *previous
	} else {
		t, e = a.initialize(ctx, auth, version, name, sum, f, size)
	}
	if e != nil {
		return "", e
	}
	if t.Status == 1 {
		if e = a.uploadOSS(ctx, f, size, &t, sum, name); e != nil {
			return "", e
		}
	}
	item, e := a.lookup(ctx, name)
	if e != nil || item.ID == "" {
		// Preserve a confirmed callback ID even if the listing is eventually consistent.
		if e != nil && !errors.Is(e, errWeb) {
			return "", e
		}
		if decimal.MatchString(t.FileID.String()) {
			return t.FileID.String(), nil
		}
		return "", ErrUncertain
	}
	if !strings.EqualFold(item.SHA1, sum) || item.Size.String() != strconv.FormatInt(size, 10) || t.Pick != "" && item.Pick != t.Pick || t.FileID != "" && t.FileID != "0" && item.ID != t.FileID {
		return "", ErrWebConflict
	}
	return item.ID.String(), nil
}

// Use the SDK for the 115 wire format, without importing the SDK HTTP client.
type webCodec interface {
	init(context.Context, *WebArchive, url.Values, string) ([]byte, error)
	link(context.Context, *WebArchive, string, string) ([]byte, []*http.Cookie, error)
}
type serviceCodec struct{}

func (serviceCodec) link(ctx context.Context, a *WebArchive, pick, ua string) (data []byte, cookies []*http.Cookie, err error) {
	defer func() {
		if recover() != nil {
			data = nil
			err = errWeb
		}
	}()
	key := m115.GenerateKey()
	params, _ := json.Marshal(map[string]string{"pickcode": pick})
	form := url.Values{"data": {m115.Encode(params, key)}}
	b, cs, e := a.control(ctx, downloadURL, url.Values{"t": {strconv.FormatInt(time.Now().Unix(), 10)}}, strings.NewReader(form.Encode()), ua)
	if e != nil {
		return nil, nil, e
	}
	var r struct {
		State bool
		Data  string
		Errno json.Number
	}
	if json.Unmarshal(b, &r) != nil {
		return nil, nil, errWeb
	}
	if r.Errno == "99" || r.Errno == "990001" {
		return nil, nil, a.authError(ctx)
	}
	if !r.State || r.Data == "" {
		return nil, nil, errWeb
	}
	data, e = m115.Decode(r.Data, key)
	if e != nil {
		return nil, nil, errWeb
	}
	return data, cs, nil
}

// Proxy ranges on the server: never forward account cookies to the player or CDN.
func (a *WebArchive) Read(ctx context.Context, name, id string, size int64, method, span, ua string) (*http.Response, string, error) {
	return a.read(ctx, name, id, size, method, span, ua, false)
}

// Playback returns either a server-side response or a verified cookieless
// CDN URL. Archive verification and previews always use Read instead.
func (a *WebArchive) Playback(ctx context.Context, name, id string, size int64, method, span, ua string) (*http.Response, string, error) {
	resp, link, err := a.read(ctx, name, id, size, method, span, ua, true)
	if resp != nil || err != nil {
		return resp, "", err
	}
	return nil, link, nil
}
func (a *WebArchive) read(ctx context.Context, name, id string, size int64, method, span, ua string, direct bool) (*http.Response, string, error) {
	item, e := a.lookup(ctx, name)
	if e != nil {
		return nil, "", e
	}
	if item.ID == "" {
		return nil, "", ErrAbsent
	}
	if id != "" && item.ID.String() != id || item.Size.String() != strconv.FormatInt(size, 10) {
		return nil, "", ErrWebConflict
	}
	b, cs, e := a.codec.link(ctx, a, item.Pick, ua)
	if e != nil {
		return nil, "", e
	}
	var files map[string]struct {
		Name string      `json:"file_name"`
		Size json.Number `json:"file_size"`
		Pick string      `json:"pick_code"`
		URL  struct{ URL string }
	}
	if json.Unmarshal(b, &files) != nil || len(files) != 1 {
		return nil, "", errWeb
	}
	entry, ok := files[item.ID.String()]
	if !ok || entry.Size != item.Size || entry.Name != name || entry.Pick != "" && entry.Pick != item.Pick {
		return nil, "", ErrWebConflict
	}
	u, e := url.Parse(entry.URL.URL)
	if e != nil || u.Scheme != "https" || u.User != nil || u.Port() != "" {
		return nil, "", errWeb
	}
	host := strings.ToLower(u.Hostname())
	cookieless := strings.HasSuffix(host, ".115cdn.net")
	if !cookieless && !strings.HasSuffix(host, ".115.com") && !strings.HasSuffix(host, ".115cdn.com") {
		return nil, "", errWeb
	}
	if direct && cookieless && id != "" && ua != "" && u.Fragment == "" {
		return nil, u.String(), nil
	}
	req, e := http.NewRequestWithContext(ctx, method, u.String(), nil)
	if e != nil {
		return nil, "", errWeb
	}
	req.Header.Set("User-Agent", ua)
	req.Header.Set("Accept-Encoding", "identity")
	req.Header.Set("Cache-Control", "no-cache")
	if span != "" {
		req.Header.Set("Range", span)
	}
	if cookieless {
		cs = nil
	}
	for _, c := range cs {
		switch strings.ToUpper(c.Name) {
		case "UID", "CID", "KID", "SEID":
			continue
		}
		if c.Valid() == nil {
			req.AddCookie(c)
		}
	}
	cl := client(a.transport)
	cl.Timeout = 0
	resp, e := cl.Do(req)
	if e != nil {
		if ctx.Err() != nil {
			return nil, "", ctx.Err()
		}
		return nil, "", errWeb
	}
	if resp.StatusCode != 200 && resp.StatusCode != 206 && resp.StatusCode != 416 {
		resp.Body.Close()
		return nil, "", ResponseError(resp.StatusCode)
	}
	return resp, item.ID.String(), nil
}
