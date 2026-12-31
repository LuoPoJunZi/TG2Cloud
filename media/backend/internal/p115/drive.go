// Package p115 provides the Media-only 115 Open API driver and its isolated probe.
package p115

import (
	"context"
	"crypto/sha1" // Required by the 115 file transfer protocol.
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

const api = "https://proapi.115.com/open/"
const agent = "TG2Cloud-Media-Probe/1"

// The scheduler needs the status, never a URL, token or upstream response body.
type ResponseError int

func (e ResponseError) Error() string { return fmt.Sprintf("upstream HTTP %d", int(e)) }

var decimal = regexp.MustCompile("^[1-9][0-9]{0,19}$")
var bucketName = regexp.MustCompile("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")

type drive struct {
	token, folder string
	client        *http.Client
}

func client(transport http.RoundTripper) *http.Client {
	return &http.Client{Transport: transport, Timeout: 2 * time.Minute, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

type result struct {
	State bool
	Code  int
	Data  json.RawMessage
	Count json.Number
}

func (d drive) call(ctx context.Context, path string, form url.Values, ua string) (result, error) {
	// Long uploads can cross a renewal. Re-read on explicit token rejection
	// and retry only a metadata GET, never replay a mutation.
	source, managed := d.client.Transport.(interface {
		AccessToken(context.Context, string) (string, error)
	})
	if managed {
		var err error
		d.token, err = source.AccessToken(ctx, "")
		if err != nil {
			return result{}, err
		}
	}
	out, err := d.request(ctx, path, form, ua)
	if managed && (out.Code == 40140125 || out.Code == 40140126) {
		d.token, err = source.AccessToken(ctx, d.token)
		if err != nil {
			return result{}, err
		}
		if path == "ufile/files" || path == "upload/get_token" || path == "user/info" {
			return d.request(ctx, path, form, ua)
		}
		return out, ResponseError(401)
	}
	return out, err
}

func (d drive) request(ctx context.Context, path string, form url.Values, ua string) (result, error) {
	var out result
	method := http.MethodPost
	target := api + path
	var body io.Reader
	if path == "ufile/files" || path == "upload/get_token" || path == "user/info" {
		method = http.MethodGet
		if len(form) > 0 {
			target += "?" + form.Encode()
		}
	} else {
		body = strings.NewReader(form.Encode())
	}
	req, err := http.NewRequestWithContext(ctx, method, target, body)
	if err != nil {
		return out, errors.New("invalid API request")
	}
	req.Header.Set("Authorization", "Bearer "+d.token)
	req.Header.Set("User-Agent", ua)
	if body != nil {
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	resp, err := d.client.Do(req)
	if err != nil {
		return out, fmt.Errorf("%s: transport failed", path)
	}
	defer resp.Body.Close()
	const limit = 2 << 20
	data, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if resp.StatusCode != 200 {
		if resp.StatusCode == 401 {
			_ = json.Unmarshal(data, &out)
		}
		return out, fmt.Errorf("%s: %w", path, ResponseError(resp.StatusCode))
	}
	if err != nil || len(data) > limit || json.Unmarshal(data, &out) != nil || !out.State || out.Code != 0 {
		return out, fmt.Errorf("%s: rejected or invalid response (code %d)", path, out.Code)
	}
	return out, nil
}

type object struct {
	ID     json.Number `json:"fid"`
	Parent json.Number `json:"pid"`
	Kind   json.Number `json:"fc"`
	Name   string      `json:"fn"`
	Size   json.Number `json:"fs"`
	Pick   string      `json:"pc"`
	SHA1   string
}

// Require a complete, stable listing. Never treat an incomplete page as absence.
func (d drive) lookup(ctx context.Context, name string) (object, error) {
	return d.list(ctx, name, nil)
}

func (d drive) list(ctx context.Context, name string, visit func(Entry) error) (object, error) {
	var found object
	total := -1
	seen := map[json.Number]bool{}
	for offset := 0; ; {
		r, err := d.call(ctx, "ufile/files", url.Values{"cid": {d.folder}, "limit": {"100"}, "offset": {strconv.Itoa(offset)}, "cur": {"1"}, "show_dir": {"1"}}, agent)
		if err != nil {
			return found, err
		}
		var entries []object
		count, err := r.Count.Int64()
		if err != nil || json.Unmarshal(r.Data, &entries) != nil || entries == nil || count < int64(offset+len(entries)) || count > 100000 || (total >= 0 && total != int(count)) || (len(entries) == 0 && count != 0) {
			return found, errors.New("incomplete test folder listing")
		}
		total = int(count)
		for _, e := range entries {
			if seen[e.ID] || e.ID == "" {
				return object{}, errors.New("unstable directory listing")
			}
			seen[e.ID] = true
			if visit != nil {
				if !decimal.MatchString(e.ID.String()) || e.Parent.String() != d.folder || e.Name == "" || (e.Kind != "0" && e.Kind != "1") {
					return object{}, errListing
				}
				size, parseErr := e.Size.Int64()
				if e.Kind != "0" && (parseErr != nil || size < 0) {
					return object{}, errListing
				}
				if err := visit(Entry{e.ID.String(), e.Name, size, e.Kind == "0"}); err != nil {
					return object{}, err
				}
				continue
			}
			if e.Name != name {
				continue
			}
			if found.ID != "" || !decimal.MatchString(e.ID.String()) || e.Parent.String() != d.folder || e.Kind.String() != "1" || e.Pick == "" {
				return object{}, errors.New("ambiguous remote identity")
			}
			found = e
		}
		offset += len(entries)
		if offset == total {
			return found, nil
		}
	}
}

type ticket struct {
	resumeID       string
	Status         int
	FileID         json.Number `json:"file_id,omitempty"`
	Pick           string      `json:"pick_code"`
	SignKey        string      `json:"sign_key"`
	Check          string      `json:"sign_check"`
	Bucket, Object string
	Callback       json.RawMessage
}

func digest(f *os.File, start, n int64) (string, error) {
	h := sha1.New()
	if _, err := io.CopyN(h, io.NewSectionReader(f, start, n), n); err != nil {
		return "", errors.New("local read failed")
	}
	return fmt.Sprintf("%X", h.Sum(nil)), nil
}

func (d drive) upload(ctx context.Context, f *os.File, name, sum string, size int64) (ticket, error) {
	if previous, err := loadTicket(ctx); err != nil {
		return ticket{}, err
	} else if previous != nil {
		if size <= partSize {
			return ticket{}, ErrWebConflict
		}
		err := d.put(ctx, f, size, previous)
		return *previous, err
	}
	var t ticket
	pre, err := digest(f, 0, min(size, 128<<10))
	if err != nil {
		return t, err
	}
	v := url.Values{"file_name": {name}, "file_size": {strconv.FormatInt(size, 10)}, "target": {"U_1_" + d.folder}, "fileid": {sum}, "preid": {pre}, "topupload": {"0"}}
	for attempt := 0; attempt < 3; attempt++ {
		r, err := d.call(ctx, "upload/init", v, agent)
		if err != nil {
			return t, err
		}
		t = ticket{}
		if json.Unmarshal(r.Data, &t) != nil {
			return t, errors.New("invalid upload ticket")
		}
		switch t.Status {
		case 2:
			return t, nil
		case 6, 7, 8:
			first, last, ok := strings.Cut(t.Check, "-")
			a, e1 := strconv.ParseInt(first, 10, 64)
			b, e2 := strconv.ParseInt(last, 10, 64)
			if !ok || e1 != nil || e2 != nil || a < 0 || b < a || b >= size || t.SignKey == "" {
				return t, errors.New("invalid file range challenge")
			}
			val, err := digest(f, a, b-a+1)
			if err != nil {
				return t, err
			}
			v.Set("sign_key", t.SignKey)
			v.Set("sign_val", val)
		case 1:
			err := d.put(ctx, f, size, &t)
			return t, err
		default:
			return t, fmt.Errorf("unrecognized upload status %d", t.Status)
		}
	}
	return t, errors.New("too many file range challenges")
}

func (d drive) put(ctx context.Context, f *os.File, size int64, t *ticket) error {
	var cb struct {
		Callback string
		Var      string `json:"callback_var"`
	}
	if !bucketName.MatchString(t.Bucket) || t.Object == "" || json.Unmarshal(t.Callback, &cb) != nil || cb.Callback == "" || cb.Var == "" {
		return errors.New("incomplete OSS ticket")
	}
	r, err := d.call(ctx, "upload/get_token", nil, agent)
	if err != nil {
		return err
	}
	var k struct{ Endpoint, AccessKeyId, AccessKeySecret, SecurityToken string }
	if json.Unmarshal(r.Data, &k) != nil || k.AccessKeyId == "" || k.AccessKeySecret == "" || k.SecurityToken == "" {
		return errors.New("invalid OSS authorization")
	}
	u, err := url.Parse(k.Endpoint)
	if err != nil || u.User != nil || (u.Scheme != "https" && u.Scheme != "http") || u.Port() != "" || !strings.HasSuffix(u.Hostname(), ".aliyuncs.com") {
		return errors.New("invalid OSS endpoint")
	}
	c, err := oss.New("https://"+u.Hostname(), k.AccessKeyId, k.AccessKeySecret, oss.SecurityToken(k.SecurityToken), oss.HTTPClient(d.client))
	if err != nil {
		return errors.New("OSS client initialization failed")
	}
	b, err := c.Bucket(t.Bucket)
	if err != nil {
		return errors.New("invalid OSS bucket")
	}
	enc := func(s string) string { return base64.StdEncoding.EncodeToString([]byte(s)) }
	var receipt []byte
	options := []oss.Option{oss.Callback(enc(cb.Callback)), oss.CallbackVar(enc(cb.Var)), oss.WithContext(ctx), oss.CallbackResult(&receipt)}
	if size <= partSize {
		err = b.PutObject(t.Object, meter.Section(ctx, f, 0, size), append(options, oss.ContentLength(size))...)
	} else {
		err = putParts(ctx, b, t, f, size, options)
	}
	if err != nil {
		var se oss.ServiceError
		if errors.As(err, &se) {
			return fmt.Errorf("OSS: %w; verify before retry", ResponseError(se.StatusCode))
		}
		return errors.New("OSS write uncertain; verify before retry")
	}
	var ack struct {
		State bool
		Data  struct {
			ID   json.Number `json:"file_id"`
			Pick string      `json:"pick_code"`
		}
	}
	if json.Unmarshal(receipt, &ack) != nil || !ack.State || !decimal.MatchString(ack.Data.ID.String()) ||
		(t.FileID != "" && t.FileID != "0" && t.FileID != ack.Data.ID) ||
		(t.Pick != "" && ack.Data.Pick != "" && t.Pick != ack.Data.Pick) {
		return errors.New("OSS callback uncertain; check test folder")
	}
	t.FileID = ack.Data.ID
	if ack.Data.Pick != "" {
		t.Pick = ack.Data.Pick
	}
	return nil
}

// Exercise multiple parts under the probe's 32 MiB cap. Each reader is a
// bounded view of the same local file, never another spool file.
const partSize int64 = 8 << 20

func putParts(ctx context.Context, b *oss.Bucket, t *ticket, f *os.File, size int64, options []oss.Option) error {
	job, parts, err := beginParts(ctx, b, t, size, partSize, oss.Sequential())
	if err != nil {
		return err
	}
	for offset := int64(len(parts)) * partSize; offset < size; offset += partSize {
		n := min(partSize, size-offset)
		partCtx, reader, stop := meter.Part(ctx, f, offset, n)
		part, err := b.UploadPart(job, reader, n, len(parts)+1, oss.WithContext(partCtx))
		stop()
		if err != nil {
			return err
		}
		if part.ETag == "" || part.PartNumber != len(parts)+1 {
			return errors.New("missing part receipt")
		}
		parts = append(parts, part)
	}
	_, err = b.CompleteMultipartUpload(job, parts, options...)
	return err
}

func (d drive) link(ctx context.Context, e object, ua string) (string, error) {
	r, err := d.call(ctx, "ufile/downurl", url.Values{"pick_code": {e.Pick}}, ua)
	if err != nil {
		return "", err
	}
	var files map[string]struct {
		URL  struct{ URL string }
		Pick string `json:"pick_code"`
		SHA1 string
	}
	if json.Unmarshal(r.Data, &files) != nil {
		return "", errors.New("invalid download result")
	}
	item, ok := files[e.ID.String()]
	u, err := url.Parse(item.URL.URL)
	if !ok || err != nil || u.Scheme != "https" || u.User != nil || u.Port() != "" || !(strings.HasSuffix(u.Hostname(), ".115.com") || strings.HasSuffix(u.Hostname(), ".115cdn.com")) ||
		(item.Pick != "" && item.Pick != e.Pick) || (item.SHA1 != "" && !strings.EqualFold(item.SHA1, e.SHA1)) {
		return "", errors.New("unverified download target")
	}
	return item.URL.URL, nil
}
