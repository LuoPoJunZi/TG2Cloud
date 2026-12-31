// Web QR workflow adapted from nianzhibai/91 backend/internal/drives/p115/qr.go
// at 2aeceecb168892596025fbfe17f2dfb5de2bddb0 (MIT, see ../drivelogin/LICENSE)
// and SheltonZhu/115driver v1.3.5 (MIT, see LICENSE.115driver).
// Keep the Media transport and fixed HTTPS destinations. No shared cookie jar.
package p115

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/drivelogin"
	"github.com/skip2/go-qrcode"
)

const (
	webQR       = "https://qrcodeapi.115.com/api/1.0/web/1.0/token"
	webStatus   = "https://qrcodeapi.115.com/get/status/"
	webExchange = "https://passportapi.115.com/app/1.0/web/1.0/login/qrcode"
	webInfo     = "https://my.115.com/?ct=ajax&ac=nav"
	webFiles    = "https://webapi.115.com/files"
	webMkdir    = "https://webapi.115.com/files/add"
)

type webReply struct {
	State              json.RawMessage
	Errno, Code        json.Number
	Data               json.RawMessage
	CID, Count, Offset json.Number
}

func webRequest(ctx context.Context, t http.RoundTripper, endpoint, cookie string, form url.Values) (webReply, error) {
	var r webReply
	switch endpoint {
	case webQR, webStatus, webExchange:
		if cookie != "" {
			return r, errLogin
		}
	case webInfo, webFiles, webMkdir:
		if cookie == "" {
			return r, errLogin
		}
	default:
		return r, errLogin
	}
	var body io.Reader
	method := "GET"
	if endpoint == webExchange || endpoint == webMkdir {
		method = "POST"
		body = strings.NewReader(form.Encode())
	} else if len(form) > 0 {
		endpoint += "?" + form.Encode()
	}
	req, err := http.NewRequestWithContext(ctx, method, endpoint, body)
	if err != nil {
		return r, errLogin
	}
	req.Header.Set("User-Agent", "Mozilla/5.0 115Browser/27.0.5.7")
	if body != nil {
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	if cookie != "" {
		req.Header.Set("Cookie", cookie)
	}
	c := client(t)
	c.Timeout = 40 * time.Second
	resp, err := c.Do(req)
	if err != nil {
		if method == "GET" && strings.HasPrefix(endpoint, webStatus) && errors.Is(err, context.DeadlineExceeded) && ctx.Err() == nil {
			return webReply{Data: json.RawMessage("null")}, nil
		}
		return r, errLogin
	}
	defer resp.Body.Close()
	if cookie != "" && resp.StatusCode == 401 {
		return r, ErrReauthorize
	}
	if resp.StatusCode == 429 {
		return r, ResponseError(429)
	}
	if resp.StatusCode != 200 {
		return r, errLogin
	}
	const limit = 2 << 20
	data, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil || len(data) > limit || json.Unmarshal(data, &r) != nil {
		return webReply{}, errLogin
	}
	if string(r.State) != "true" && string(r.State) != "1" {
		if cookie != "" && (r.Errno == "99" || r.Errno == "990001" || r.Code == "99" || r.Code == "990001") {
			return r, ErrReauthorize
		}
		if cookie == "" && (r.Code == "40199002" || r.Errno == "40199002" || string(r.State) == "0") {
			return r, ErrReauthorize
		}
		return r, errLogin
	}
	return r, nil
}

// StartWeb deliberately has no OAuth client id and never returns credentials to HTML.
func StartWeb(ctx context.Context, t http.RoundTripper) (drivelogin.Challenge, error) {
	var ch drivelogin.Challenge
	r, err := webRequest(ctx, t, webQR, "", nil)
	var s struct {
		UID, Sign, QRCode string
		Time              int64
	}
	if err != nil || json.Unmarshal(r.Data, &s) != nil || s.UID == "" || s.Sign == "" || s.Time <= 0 || s.QRCode == "" || len(s.QRCode) > 1024 {
		return ch, errLogin
	}
	png, e := qrcode.Encode(s.QRCode, qrcode.Medium, 256)
	if e != nil {
		return ch, errLogin
	}
	ch.QRImageDataURL = "data:image/png;base64," + base64.StdEncoding.EncodeToString(png)
	ch.Poll = func(ctx context.Context) (drivelogin.Status, error) {
		r, e := webRequest(ctx, t, webStatus, "", url.Values{"uid": {s.UID}, "sign": {s.Sign}, "time": {strconv.FormatInt(s.Time, 10)}, "_": {strconv.FormatInt(time.Now().Unix(), 10)}})
		if e == ErrReauthorize {
			return drivelogin.Status{State: drivelogin.Expired}, nil
		}
		if e != nil {
			return drivelogin.Status{}, errLogin
		}
		var p struct{ Status int }
		if string(r.Data) != "[]" && json.Unmarshal(r.Data, &p) != nil {
			return drivelogin.Status{}, errLogin
		}
		switch p.Status {
		case 0:
			return drivelogin.Status{State: drivelogin.Waiting}, nil
		case 1:
			return drivelogin.Status{State: drivelogin.Scanned}, nil
		case -1:
			return drivelogin.Status{State: drivelogin.Expired}, nil
		case -2:
			return drivelogin.Status{State: drivelogin.Rejected}, nil
		case 2:
			r, e = webRequest(ctx, t, webExchange, "", url.Values{"account": {s.UID}, "app": {"web"}})
			var login struct {
				Cookie map[string]string
				ID     json.Number `json:"user_id"`
			}
			if e != nil || json.Unmarshal(r.Data, &login) != nil || !decimal.MatchString(login.ID.String()) {
				return drivelogin.Status{State: drivelogin.Failed}, nil
			}
			var parts []string
			for _, name := range []string{"UID", "CID", "SEID", "KID"} {
				v := login.Cookie[name]
				if name == "KID" && v == "" {
					continue
				}
				if v == "" || strings.ContainsAny(v, " ;,") || (&http.Cookie{Name: name, Value: v}).Valid() != nil {
					return drivelogin.Status{State: drivelogin.Failed}, nil
				}
				parts = append(parts, name+"="+v)
			}
			return drivelogin.Status{State: drivelogin.Success, Credentials: map[string]string{"cookie": strings.Join(parts, "; "), "uid": login.ID.String()}}, nil
		default:
			return drivelogin.Status{State: drivelogin.Failed}, nil
		}
	}
	return ch, nil
}

func WebAccount(ctx context.Context, t http.RoundTripper, cookie string) (string, error) {
	r, e := webRequest(ctx, t, webInfo, cookie, nil)
	if e != nil {
		return "", e
	}
	var data struct {
		ID json.Number `json:"user_id"`
	}
	if json.Unmarshal(r.Data, &data) != nil || !decimal.MatchString(data.ID.String()) {
		return "", errLogin
	}
	return data.ID.String(), nil
}

func WebFolders(ctx context.Context, t http.RoundTripper, cookie, parent string, offset int) ([]Folder, int, error) {
	if parent != "0" && !decimal.MatchString(parent) || offset < 0 || offset > 1<<31 {
		return nil, 0, errLogin
	}
	r, e := webRequest(ctx, t, webFiles, cookie, url.Values{"cid": {parent}, "show_dir": {"1"}, "limit": {"50"}, "offset": {strconv.Itoa(offset)}, "o": {"file_name"}, "asc": {"1"}, "format": {"json"}})
	if e != nil {
		return nil, 0, e
	}
	var entries []struct {
		CID, PID json.Number
		FID      json.RawMessage
		Name     string `json:"n"`
	}
	count, err := r.Count.Int64()
	if err != nil || r.CID.String() != parent || r.Offset.String() != strconv.Itoa(offset) || json.Unmarshal(r.Data, &entries) != nil || entries == nil || len(entries) > 50 || count < int64(offset+len(entries)) || len(entries) == 0 && count > int64(offset) {
		return nil, 0, errLogin
	}
	var folders []Folder
	for _, entry := range entries {
		switch string(entry.FID) {
		case "", `""`, "0", `"0"`:
		default:
			continue
		}
		if entry.PID.String() != parent || !decimal.MatchString(entry.CID.String()) || entry.Name == "" || entry.CID.String() == parent {
			return nil, 0, errLogin
		}
		folders = append(folders, Folder{entry.CID.String(), entry.Name})
	}
	next := offset + len(entries)
	if int64(next) >= count {
		next = 0
	}
	return folders, next, nil
}

func WebCreate(ctx context.Context, t http.RoundTripper, cookie, parent, name string) (Folder, error) {
	if parent != "0" && !decimal.MatchString(parent) || name == "" || name == "." || name == ".." || len(name) > 255 || strings.ContainsAny(name, "/\\\r\n\x00") {
		return Folder{}, errLogin
	}
	// Leave time to reconcile a lost response by listing the parent.
	writeCtx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	r, e := webRequest(writeCtx, t, webMkdir, cookie, url.Values{"pid": {parent}, "cname": {name}})
	if e != nil {
		if e == errLogin && ctx.Err() == nil {
			return Folder{Name: name}, ErrUncertain
		}
		return Folder{}, e
	}
	if !decimal.MatchString(r.CID.String()) || r.CID.String() == parent {
		return Folder{Name: name}, ErrUncertain
	}
	return Folder{r.CID.String(), name}, nil
}
