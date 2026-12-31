package p115

import (
	"io"
	"net/http"
	"strings"
	"testing"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/drivelogin"
)

type webStub func(*http.Request) *http.Response

func (s webStub) RoundTrip(r *http.Request) (*http.Response, error) { return s(r), nil }
func webResponse(data string) *http.Response {
	return &http.Response{StatusCode: 200, Header: http.Header{}, Body: io.NopCloser(strings.NewReader(data))}
}
func TestWebBoundaries(t *testing.T) {
	calls := 0
	stub := webStub(func(r *http.Request) *http.Response {
		calls++
		if r.URL.Host != "webapi.115.com" {
			t.Fatal("followed redirect")
		}
		resp := webResponse("")
		resp.StatusCode = 302
		resp.Header.Set("Location", "https://example.invalid/")
		return resp
	})
	ctx := t.Context()
	if _, _, e := WebFolders(ctx, stub, "fixture", "0", 0); e == nil || calls != 1 {
		t.Fatal("redirect accepted")
	}
	if _, e := webRequest(ctx, stub, webQR, "fixture", nil); e == nil || calls != 1 {
		t.Fatal("cookie sent outside account endpoints")
	}
	for _, raw := range []string{
		`{"state":true,"cid":123,"offset":0,"count":0,"data":[]}`,
		`{"state":true,"cid":0,"offset":0,"count":1,"data":[{"cid":42,"pid":2,"n":"wrong parent"}]}`,
		`{"state":true,"cid":0,"offset":0,"count":1,"data":[]}`,
		`{"state":true,"cid":0,"offset":2,"count":0,"data":[]}`,
	} {
		if _, _, e := WebFolders(ctx, webStub(func(*http.Request) *http.Response { return webResponse(raw) }), "fixture", "0", 0); e == nil {
			t.Fatal("invalid listing accepted")
		}
	}
}
func TestWebExchangeRejectsMissingOrUnsafeCookie(t *testing.T) {
	for _, cookie := range []string{`{"UID":"1","CID":"fixture"}`, `{"UID":"1","CID":"fixture","SEID":"bad;injected"}`} {
		stub := webStub(func(r *http.Request) *http.Response {
			switch r.URL.Host + r.URL.Path {
			case "qrcodeapi.115.com/api/1.0/web/1.0/token":
				return webResponse(`{"state":1,"data":{"uid":"fixture","time":1,"sign":"fixture","qrcode":"fixture"}}`)
			case "qrcodeapi.115.com/get/status/":
				return webResponse(`{"state":1,"data":{"status":2}}`)
			default:
				return webResponse(`{"state":1,"data":{"user_id":"1","cookie":` + cookie + `}}`)
			}
		})
		ch, err := StartWeb(t.Context(), stub)
		if err != nil {
			t.Fatal(err)
		}
		s, e := ch.Poll(t.Context())
		if e != nil || s.State != drivelogin.Failed || s.Credentials != nil {
			t.Fatal("accepted invalid credential")
		}
	}
}
