package p115

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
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

const passport = "https://passportapi.115.com/open/"

var ErrReauthorize = errors.New("115 authorization expired")
var errLogin = errors.New("115 authorization unavailable")

type Tokens struct {
	Access  string `json:"access_token"`
	Refresh string `json:"refresh_token"`
	Seconds int64  `json:"expires_in"`
}

func authRequest(ctx context.Context, t http.RoundTripper, path string, v url.Values, out any) error {
	ctx, cancel := context.WithTimeout(ctx, 12*time.Second)
	defer cancel()
	poll := path == "status"
	var req *http.Request
	var err error
	if poll {
		req, err = http.NewRequestWithContext(ctx, "GET", "https://qrcodeapi.115.com/get/status/?"+v.Encode(), nil)
	} else {
		req, err = http.NewRequestWithContext(ctx, "POST", passport+path, strings.NewReader(v.Encode()))
	}
	if err != nil {
		return errLogin
	}
	if !poll {
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	resp, err := client(t).Do(req)
	if err != nil {
		if poll && ctx.Err() == context.DeadlineExceeded {
			return nil
		}
		return errLogin
	}
	defer resp.Body.Close()
	var r struct {
		State json.RawMessage
		Code  int
		Data  json.RawMessage
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 65537))
	if err != nil || len(b) > 65536 || json.Unmarshal(b, &r) != nil {
		return errLogin
	}
	switch r.Code {
	case 40140116, 40140119, 40140120, 40140137:
		return ErrReauthorize
	}
	if poll && string(r.State) == "0" {
		return ErrReauthorize
	}
	if resp.StatusCode != 200 || r.Code != 0 || (string(r.State) != "1" && string(r.State) != "true") {
		return errLogin
	}
	if poll && (len(r.Data) == 0 || string(r.Data) == "[]") {
		return nil
	}
	if json.Unmarshal(r.Data, out) != nil {
		return errLogin
	}
	return nil
}

func exchange(ctx context.Context, t http.RoundTripper, path string, v url.Values) (Tokens, error) {
	var tok Tokens
	if err := authRequest(ctx, t, path, v, &tok); err != nil {
		return Tokens{}, err
	}
	if tok.Access == "" || tok.Refresh == "" || tok.Seconds <= 0 || tok.Seconds > 86400 || strings.ContainsAny(tok.Access, " \t\r\n") {
		return Tokens{}, errLogin
	}
	return tok, nil
}
func Renew(ctx context.Context, t http.RoundTripper, refresh string) (Tokens, error) {
	return exchange(ctx, t, "refreshToken", url.Values{"refresh_token": {refresh}})
}

func Start(ctx context.Context, t http.RoundTripper, app string) (drivelogin.Challenge, error) {
	var ch drivelogin.Challenge
	if !decimal.MatchString(app) {
		return ch, errLogin
	}
	var seed [48]byte
	rand.Read(seed[:])
	verifier := base64.RawURLEncoding.EncodeToString(seed[:])
	hash := sha256.Sum256([]byte(verifier))
	var device struct {
		UID, Sign, QRCode string
		Time              json.Number
	}
	err := authRequest(ctx, t, "authDeviceCode", url.Values{"client_id": {app}, "code_challenge_method": {"sha256"}, "code_challenge": {base64.RawURLEncoding.EncodeToString(hash[:])}}, &device)
	if err != nil || device.UID == "" || device.Sign == "" || device.Time == "" || device.QRCode == "" || len(device.QRCode) > 1024 {
		return ch, errLogin
	}
	png, err := qrcode.Encode(device.QRCode, qrcode.Medium, 320)
	if err != nil {
		return ch, errLogin
	}
	ch.QRImageDataURL = "data:image/png;base64," + base64.StdEncoding.EncodeToString(png)
	ch.Poll = func(ctx context.Context) (drivelogin.Status, error) {
		var p struct{ Status int }
		err := authRequest(ctx, t, "status", url.Values{"uid": {device.UID}, "time": {device.Time.String()}, "sign": {device.Sign}}, &p)
		if err == ErrReauthorize {
			return drivelogin.Status{State: drivelogin.Expired}, nil
		}
		if err != nil {
			return drivelogin.Status{}, err
		}
		switch p.Status {
		case 0:
			return drivelogin.Status{State: drivelogin.Waiting}, nil
		case 1:
			return drivelogin.Status{State: drivelogin.Scanned}, nil
		case 2:
			tok, err := exchange(ctx, t, "deviceCodeToToken", url.Values{"uid": {device.UID}, "code_verifier": {verifier}})
			if err != nil {
				return drivelogin.Status{State: drivelogin.Failed}, nil
			}
			return drivelogin.Status{State: drivelogin.Success, Credentials: map[string]string{"access": tok.Access, "refresh": tok.Refresh, "expires": strconv.FormatInt(time.Now().Unix()+tok.Seconds, 10)}}, nil
		default:
			return drivelogin.Status{State: drivelogin.Rejected}, nil
		}
	}
	return ch, nil
}

func Account(ctx context.Context, t http.RoundTripper, access string) (string, error) {
	r, err := (drive{token: access, client: client(t)}).call(ctx, "user/info", nil, agent)
	var info struct {
		ID json.Number `json:"user_id"`
	}
	if err != nil || json.Unmarshal(r.Data, &info) != nil || !decimal.MatchString(info.ID.String()) {
		return "", errLogin
	}
	return info.ID.String(), nil
}

type Folder struct{ ID, Name string }

func Folders(ctx context.Context, t http.RoundTripper, access, parent string, offset int) ([]Folder, int, error) {
	if parent != "0" && !decimal.MatchString(parent) || offset < 0 {
		return nil, 0, errLogin
	}
	r, err := (drive{token: access, client: client(t)}).call(ctx, "ufile/files", url.Values{"cid": {parent}, "show_dir": {"1"}, "cur": {"1"}, "limit": {"50"}, "offset": {strconv.Itoa(offset)}}, agent)
	var entries []object
	count, e := r.Count.Int64()
	if err != nil || e != nil || json.Unmarshal(r.Data, &entries) != nil || entries == nil || count < int64(offset+len(entries)) || len(entries) == 0 && count > int64(offset) {
		return nil, 0, errLogin
	}
	var dirs []Folder
	for _, f := range entries {
		if f.Kind == "0" && f.Parent.String() == parent && decimal.MatchString(f.ID.String()) && f.Name != "" {
			dirs = append(dirs, Folder{f.ID.String(), f.Name})
		}
	}
	next := offset + len(entries)
	if int64(next) >= count {
		next = 0
	}
	return dirs, next, nil
}
